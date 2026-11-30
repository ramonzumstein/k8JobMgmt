#!/usr/bin/env python3
"""Fault injection against the job API under steady load, then the stress invariants.

Run `make chaos`. Needs the cluster, the deployed chart and kubectl on PATH.
Scenarios: pod-kill, rolling-restart, s3-outage, and with --include-apiserver-outage also
apiserver-outage. Each one runs: load, fault, recovery, load stop, completion wait, verify.
Exit codes: 0 all invariants hold, 1 an invariant failed, 2 setup error, 130 interrupted.
"""

import argparse
import contextlib
import os
import random
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from lib import auth
from lib.api import ApiClient, status_counts
from lib.artifacts import cluster_artifacts
from lib.kube import Docker, Kube, KubeError, KubeLike
from lib.load import (
    SteadyLoad,
    cleanup,
    new_run_id,
    resolve_unconfirmed,
    wait_for_completion,
)
from lib.report import checks_as_dicts, render_checks, render_table, write_json
from lib.tracker import Tracker
from lib.verify import (
    Check,
    FaultWindow,
    check_outage_behavior,
    counted_delta,
    read_counts,
    verify_run,
)

EXIT_OK, EXIT_FAILED, EXIT_SETUP, EXIT_INTERRUPTED = 0, 1, 2, 130
API_DEPLOYMENT = "deploy/job-api"
S3_DEPLOYMENT = "deploy/seaweedfs"
MANIFEST = "/etc/kubernetes/manifests/kube-apiserver.yaml"
# Outside the manifests directory, so the kubelet stops the static pod.
HELD = "/etc/kubernetes/kube-apiserver.yaml.held"
DEFAULT_SCENARIOS = ("pod-kill", "rolling-restart", "s3-outage")


class ScenarioError(Exception):
    """The system did not recover in time. The run goes on and reports it."""


@dataclass
class Context:
    args: argparse.Namespace
    client: ApiClient
    kube: KubeLike
    docker: Docker
    tracker: Tracker
    before: dict
    sleep: Callable[[float], None] = time.sleep
    rng: random.Random = field(default_factory=random.Random)
    windows: list[FaultWindow] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    info: dict = field(default_factory=dict)

    def note(self, event: str) -> None:
        self.events.append(event)

    @contextlib.contextmanager
    def window(self, label: str, tolerate_http_errors: bool = True):
        """Mark the time of a fault. Requests inside it may fail in the allowed ways.

        The window ends `grace` seconds late. The Service and the ingress need that
        long to drop a dead endpoint.
        """
        start = time.time()
        self.note(f"fault:begin {label}")
        try:
            yield
        finally:
            end = time.time() + self.args.grace
            self.windows.append(FaultWindow(start, end, label, tolerate_http_errors))
            self.note(f"fault:end {label}")

    def wait_until(self, what: str, predicate: Callable[[], bool], timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if predicate():
                    return
            except KubeError:
                pass  # kubectl can fail while the thing it asks about recovers
            if time.monotonic() > deadline:
                raise ScenarioError(f"{what} did not happen within {timeout:.0f}s")
            self.sleep(1.0)

    def tolerant(self, call: Callable, default=None):
        """Run a kubectl call that may fail. Return `default` on failure."""
        try:
            return call()
        except KubeError:
            return default


class Scenario:
    name = ""
    strict_health = False

    def inject(self, ctx: Context) -> None:
        raise NotImplementedError

    def extra_checks(self, ctx: Context, results: list) -> list[Check]:
        return []


class PodKill(Scenario):
    name = "pod-kill"

    def inject(self, ctx: Context) -> None:
        pods = [p.name for p in ctx.kube.api_pods() if p.ready and not p.terminating]
        if len(pods) < 2:
            raise ScenarioError(f"need 2 ready API pods, found {len(pods)}")
        victim = ctx.rng.choice(sorted(pods))
        with ctx.window(self.name):
            ctx.note(f"fault:delete_pod {victim}")
            ctx.kube.delete_pod(victim)

            def recovered() -> bool:
                now = [p for p in ctx.kube.api_pods() if p.ready and not p.terminating]
                return victim not in [p.name for p in now] and len(now) >= len(pods)

            ctx.wait_until("a replacement pod", recovered, ctx.args.recover_timeout)
        ctx.info["killed_pod"] = victim


class RollingRestart(Scenario):
    name = "rolling-restart"

    def inject(self, ctx: Context) -> None:
        with ctx.window(self.name):
            ctx.note("fault:rollout_restart")
            ctx.kube.rollout_restart(API_DEPLOYMENT)
            try:
                ctx.kube.rollout_status(API_DEPLOYMENT, ctx.args.recover_timeout)
            except KubeError as exc:
                raise ScenarioError(f"rollout did not finish: {exc}") from exc


class S3Outage(Scenario):
    name = "s3-outage"

    def inject(self, ctx: Context) -> None:
        replicas = ctx.kube.replicas(S3_DEPLOYMENT, namespace=ctx.args.storage_namespace) or 1
        # No HTTP error is allowed here. POST /jobs does not need S3.
        with ctx.window(self.name, tolerate_http_errors=False):
            try:
                ctx.note("fault:scale seaweedfs to 0")
                ctx.kube.scale(S3_DEPLOYMENT, 0, namespace=ctx.args.storage_namespace)
                ctx.sleep(ctx.args.s3_hold)
            finally:
                ctx.note("fault:scale seaweedfs back")
                self._scale_back(ctx, replicas)
            try:
                ctx.kube.rollout_status(
                    S3_DEPLOYMENT, ctx.args.recover_timeout, namespace=ctx.args.storage_namespace
                )
            except KubeError as exc:
                raise ScenarioError(f"SeaweedFS did not come back: {exc}") from exc

    @staticmethod
    def _scale_back(ctx: Context, replicas: int) -> None:
        for _ in range(3):
            try:
                ctx.kube.scale(S3_DEPLOYMENT, replicas, namespace=ctx.args.storage_namespace)
                return
            except KeyboardInterrupt:
                continue  # a second Ctrl-C must not leave the store down
            except KubeError:
                ctx.sleep(1.0)
        raise ScenarioError("could not scale SeaweedFS back up")

    def extra_checks(self, ctx: Context, results: list) -> list[Check]:
        _, errors = counted_delta(ctx.before, read_counts(ctx.kube))
        return [
            Check(
                "s3_outage_was_felt",
                errors > 0,
                f"s3_upload_errors_total rose by {errors:.0f}; 0 means no job finished "
                "during the outage, so the test proved little",
                level="warn",
            )
        ]


def pods_reach_kubernetes(kube) -> bool:
    """True when every ready API pod reports k8s_api_reachable 1."""
    pods = [p for p in kube.api_pods() if p.ready and not p.terminating]
    if not pods:
        return False
    for pod in pods:
        lines = kube.pod_metrics(pod.name).splitlines()
        values = [line.split()[-1] for line in lines if line.startswith("k8s_api_reachable ")]
        if values != ["1.0"]:
            return False
    return True


class ApiserverOutage(Scenario):
    name = "apiserver-outage"
    strict_health = True

    def inject(self, ctx: Context) -> None:
        node = f"{ctx.args.cluster_name}-control-plane"
        self._restore(ctx, node)  # a leftover from an aborted run
        with ctx.window(self.name):
            try:
                ctx.note("fault:move kube-apiserver manifest out")
                ctx.docker.exec(node, "mv", MANIFEST, HELD)
                ctx.sleep(ctx.args.apiserver_hold / 2)
                failed = ctx.tolerant(ctx.kube.api_pods) is None
                ctx.info["kubectl_failed_during_outage"] = failed
                ctx.note("kubectl during outage: " + ("failed" if failed else "worked"))
                ctx.sleep(ctx.args.apiserver_hold / 2)
            finally:
                self._restore(ctx, node)
            ctx.wait_until("the API server", ctx.kube.api_ready, ctx.args.recover_timeout)
            # Host kubectl uses the node port. Pods use the kubernetes Service.
            # kube-proxy needs time to route the Service again. Wait for the app.
            ctx.wait_until(
                "the API pods reaching the Kubernetes API",
                lambda: pods_reach_kubernetes(ctx.kube),
                ctx.args.recover_timeout,
            )
            ctx.note("fault:pods reach the Kubernetes API")

    @staticmethod
    def _restore(ctx: Context, node: str) -> None:
        """Move the manifest back. It is safe to run twice. Ctrl-C cannot skip it."""
        ctx.note("fault:move kube-apiserver manifest back")
        command = f"if [ -f {HELD} ]; then mv {HELD} {MANIFEST}; fi"
        for _ in range(3):
            try:
                ctx.docker.exec(node, "sh", "-c", command)
                return
            except KeyboardInterrupt:
                continue
            except KubeError:
                time.sleep(1.0)
        print(
            f"WARNING: could not restore {MANIFEST} on {node}. Run: "
            f"docker exec {node} mv {HELD} {MANIFEST}",
            file=sys.stderr,
        )

    def extra_checks(self, ctx: Context, results: list) -> list[Check]:
        window = next(w for w in ctx.windows if w.label == self.name)
        return check_outage_behavior(results, window)


SCENARIOS: dict[str, type[Scenario]] = {
    cls.name: cls for cls in (PodKill, RollingRestart, S3Outage, ApiserverOutage)
}


@dataclass
class ScenarioResult:
    name: str
    checks: list[Check]
    summary: dict

    @property
    def ok(self) -> bool:
        return all(c.ok or c.level == "warn" for c in self.checks)


def run_scenario(
    scenario: Scenario,
    args: argparse.Namespace,
    client: ApiClient,
    kube: KubeLike,
    docker: Docker,
    open_artifacts: Callable,
    sleep: Callable[[float], None] = time.sleep,
    load_factory: Callable | None = None,
    rng: random.Random | None = None,
    say: Callable[[str], None] = print,
) -> ScenarioResult:
    run_id = new_run_id()
    prefix = f"chaos-{scenario.name}-{run_id}-"
    tracker = Tracker()
    ctx = Context(
        args,
        client,
        kube,
        docker,
        tracker,
        read_counts(kube),
        sleep=sleep,
        rng=rng or random.Random(),
    )
    make_load = load_factory or (
        lambda: SteadyLoad(client, tracker, prefix, args.command, args.rate, args.retry_every)
    )
    load = make_load()
    checks: list[Check] = []

    say(f"== {scenario.name}: load starts, prefix {prefix}")
    ctx.note("load:start")
    load.start()
    try:
        if not load.wait_for_accepted(args.warmup_jobs, timeout=60):
            raise ScenarioError(f"fewer than {args.warmup_jobs} jobs accepted before the fault")
        try:
            scenario.inject(ctx)
            ctx.note("fault:recovered")
            checks.append(Check("recovered", True, "the system came back within the timeout"))
        except ScenarioError as exc:
            checks.append(Check("recovered", False, str(exc)))
        sleep(args.cooldown)
    except ScenarioError as exc:
        checks.append(Check("load_started", False, str(exc)))
    finally:
        ctx.note("load:stop")
        load.stop()

    resolve_unconfirmed(client, tracker, args.command)
    say(f"== {scenario.name}: waiting for {len(tracker.accepted())} jobs to finish")
    ctx.note("wait:completion")
    completion = wait_for_completion(kube, tracker, args.wait_timeout, sleep=sleep)

    say(f"== {scenario.name}: verification")
    ctx.note("verify")
    with open_artifacts() as artifacts:
        report = verify_run(
            tracker,
            kube,
            artifacts,
            prefix,
            ctx.before,
            client.snapshot,
            ctx.windows,
            strict_health=scenario.strict_health,
            settle_timeout=args.settle_timeout,
            sleep=sleep,
        )
    checks += report.checks
    checks += scenario.extra_checks(ctx, client.snapshot())

    if not args.keep:
        failures = cleanup(client, sorted(tracker.accepted()), 8)
        if failures:
            checks.append(Check("cleanup", False, f"{failures} deletes failed", "warn"))

    results = client.snapshot()
    summary = {
        "scenario": scenario.name,
        "prefix": prefix,
        "jobs_accepted": len(tracker.accepted()),
        "requests": len(results),
        "status_counts": status_counts(results),
        "completion_done": completion.done,
        "windows": [
            {
                "label": w.label,
                "start": w.start,
                "end": w.end,
                "tolerates_http_errors": w.tolerate_http_errors,
            }
            for w in ctx.windows
        ],
        "events": ctx.events,
        "info": ctx.info,
        "checks": checks_as_dicts(checks),
    }
    return ScenarioResult(scenario.name, checks, summary)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Chaos scenarios for the job API.")
    p.add_argument("--base-url", default="http://127.0.0.1:80", help="address to connect to")
    p.add_argument("--host", default="jobs.localtest.me", help="Host header, the Ingress host")
    p.add_argument("--namespace", default=os.environ.get("NAMESPACE", "jobs"))
    p.add_argument("--cluster-name", default=os.environ.get("CLUSTER_NAME", "jobplatform"))
    p.add_argument("--context", default=None, help="kubectl context, default is the current one")
    p.add_argument(
        "--scenario",
        action="append",
        choices=sorted(SCENARIOS),
        help="run this scenario, repeat for several. Default: all but apiserver-outage",
    )
    p.add_argument(
        "--include-apiserver-outage",
        action="store_true",
        help="opt in to stopping kube-apiserver on the Kind control-plane node",
    )
    p.add_argument("--command", default="sleep 3", help="command of every job")
    auth.add_arguments(p)
    p.add_argument("--rate", type=float, default=2.0, help="new jobs per second")
    p.add_argument(
        "--retry-every",
        type=int,
        default=4,
        help="every Nth request repeats an accepted name",
    )
    p.add_argument("--warmup-jobs", type=int, default=5, help="jobs accepted before the fault")
    p.add_argument("--cooldown", type=float, default=10, help="seconds of load after recovery")
    p.add_argument(
        "--grace",
        type=float,
        default=10,
        help="seconds a fault window lasts after the fault",
    )
    p.add_argument("--s3-hold", type=float, default=45, help="seconds SeaweedFS stays down")
    p.add_argument(
        "--apiserver-hold",
        type=float,
        default=60,
        help="seconds kube-apiserver stays down",
    )
    p.add_argument("--recover-timeout", type=float, default=180)
    p.add_argument("--wait-timeout", type=float, default=300, help="seconds for all jobs to finish")
    p.add_argument(
        "--settle-timeout",
        type=float,
        default=180,
        # A hard kill leaves a claim. Takeover needs claim timeout 120 s + resync 30 s.
        help="seconds for artifacts and counters",
    )
    p.add_argument("--request-timeout", type=float, default=10)
    p.add_argument(
        "--keep",
        action="store_true",
        help="keep the jobs, do not delete them at the end",
    )
    p.add_argument("--summary", default="build/chaos-summary.json", help="JSON summary path")
    return p


def select_scenarios(args: argparse.Namespace) -> list[str]:
    chosen = list(args.scenario or DEFAULT_SCENARIOS)
    if args.include_apiserver_outage and "apiserver-outage" not in chosen:
        chosen.append("apiserver-outage")
    if "apiserver-outage" in chosen and not args.include_apiserver_outage:
        raise SystemExit("apiserver-outage is opt-in. Add --include-apiserver-outage.")
    return chosen


def verdict_table(results: list[ScenarioResult]) -> str:
    rows = []
    for r in results:
        failed = [c.name for c in r.checks if not c.ok and c.level == "error"]
        warned = [c.name for c in r.checks if not c.ok and c.level == "warn"]
        rows.append(
            [
                r.name,
                "PASS" if r.ok else "FAIL",
                str(r.summary["jobs_accepted"]),
                str(r.summary["requests"]),
                " ".join(f"{k}:{v}" for k, v in r.summary["status_counts"].items()),
                ", ".join(failed) or "-",
                ", ".join(warned) or "-",
            ]
        )
    return render_table(
        ["scenario", "verdict", "jobs", "requests", "statuses", "failed", "warnings"],
        rows,
    )


def main(argv: list[str] | None = None, deps: dict | None = None) -> int:
    args = build_parser().parse_args(argv)
    names = select_scenarios(args)
    deps = deps or {}
    kube = deps.get("kube") or Kube(args.namespace, args.context)
    docker = deps.get("docker") or Docker()
    if "client" in deps:
        new_client = deps["client"]
    else:
        token = auth.resolve_token(args, kube)

        def new_client():
            return ApiClient(args.base_url, args.host, args.request_timeout, token=token)

    open_artifacts = deps.get("open_artifacts") or (
        lambda: cluster_artifacts(kube, namespace=args.storage_namespace)
    )

    probe = new_client().request("GET", "/health", record=False)
    if probe.status != 200:
        print(f"setup error: {args.base_url}/health answered {probe.status} {probe.error or ''}")
        return EXIT_SETUP
    try:
        kube.list_jobs()
    except KubeError as exc:
        print(f"setup error: {exc}")
        return EXIT_SETUP

    results: list[ScenarioResult] = []
    try:
        for name in names:
            result = run_scenario(
                SCENARIOS[name](), args, new_client(), kube, docker, open_artifacts
            )
            print()
            print(render_checks(result.checks))
            print()
            results.append(result)
    except KeyboardInterrupt:
        print(
            "\ninterrupted. Faults were undone by the scenario cleanup.",
            file=sys.stderr,
        )
        return EXIT_INTERRUPTED
    finally:
        if results:
            path = write_json(args.summary, {"scenarios": [r.summary for r in results]})
            print(f"summary written to {path}")

    print(verdict_table(results))
    ok = all(r.ok for r in results)
    print(f"\nRESULT: {'PASS' if ok else 'FAIL'}")
    return EXIT_OK if ok else EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
