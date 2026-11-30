#!/usr/bin/env python3
"""Stress test of the job API: load, duplicate submits, completion wait, verification.

Run `make stress`. Needs the cluster, the deployed chart and kubectl on PATH.
Exit codes: 0 all invariants hold, 1 an invariant or the strict SLO failed, 2 setup error.
"""

import argparse
import contextlib
import os
import sys
import time
from collections.abc import Callable

from lib import auth
from lib.api import ApiClient, status_counts
from lib.artifacts import cluster_artifacts
from lib.kube import Kube, KubeError, KubeLike
from lib.load import (
    cleanup,
    duplicate_probe,
    new_run_id,
    submit_many,
    wait_for_completion,
)
from lib.report import checks_as_dicts, render_checks, render_table, write_json
from lib.stats import SLO_TARGET, SLO_THRESHOLD_SECONDS, latency_summary, slo_verdict
from lib.tracker import Tracker
from lib.verify import Check, read_counts, verify_run

EXIT_OK, EXIT_FAILED, EXIT_SETUP = 0, 1, 2


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Stress test of the job API.")
    p.add_argument("--base-url", default="http://127.0.0.1:80", help="address to connect to")
    p.add_argument("--host", default="jobs.localtest.me", help="Host header, the Ingress host")
    p.add_argument("--namespace", default=os.environ.get("NAMESPACE", "jobs"))
    p.add_argument("--context", default=None, help="kubectl context, default is the current one")
    p.add_argument("--jobs", type=int, default=100, help="number of unique jobs")
    p.add_argument(
        "--concurrency", type=int, default=20, help="parallel requests in the load phase"
    )
    p.add_argument("--command", default="sleep 2", help="command of every job")
    p.add_argument("--duplicates", type=int, default=20, help="identical concurrent requests")
    p.add_argument("--wait-timeout", type=float, default=300, help="seconds for all jobs to finish")
    p.add_argument(
        "--settle-timeout", type=float, default=90, help="seconds for artifacts and counters"
    )
    p.add_argument("--request-timeout", type=float, default=10)
    p.add_argument(
        "--keep", action="store_true", help="keep the jobs, do not delete them at the end"
    )
    p.add_argument(
        "--strict-slo", action="store_true", help="exit 1 when the latency SLO is missed"
    )
    p.add_argument("--summary", default="build/stress-summary.json", help="JSON summary path")
    auth.add_arguments(p)
    return p


def run(
    args: argparse.Namespace,
    client: ApiClient,
    kube: KubeLike,
    open_artifacts: Callable,
    sleep: Callable[[float], None] = time.sleep,
    out=sys.stdout,
) -> tuple[int, dict]:
    def say(text: str = "") -> None:
        print(text, file=out, flush=True)

    health = client.request("GET", "/health", record=False)
    if health.status != 200:
        say(f"setup error: {args.base_url}/health answered {health.status} {health.error or ''}")
        return EXIT_SETUP, {}
    try:
        before = read_counts(kube)
        kube.list_jobs()
    except KubeError as exc:
        say(f"setup error: {exc}")
        return EXIT_SETUP, {}

    run_id = new_run_id()
    prefix = f"stress-{run_id}-"
    tracker = Tracker()
    names = [f"{prefix}{i:05d}" for i in range(1, args.jobs + 1)]

    say(f"== load: {args.jobs} jobs, concurrency {args.concurrency}, prefix {prefix}")
    t0 = time.perf_counter()
    submit_many(client, tracker, names, args.command, args.concurrency)
    load_seconds = time.perf_counter() - t0
    load_results = [r for r in client.snapshot() if r.phase == "load"]

    say(f"== duplicate submit: {args.duplicates} identical requests")
    probe_checks = duplicate_probe(client, tracker, f"{prefix}dup", args.command, args.duplicates)

    say(f"== waiting for {len(tracker.accepted())} jobs to finish (up to {args.wait_timeout:.0f}s)")
    completion = wait_for_completion(kube, tracker, args.wait_timeout, sleep=sleep)

    say("== verification")
    results_before_cleanup = client.snapshot()
    with open_artifacts() as artifacts:
        report = verify_run(
            tracker,
            kube,
            artifacts,
            prefix,
            before,
            client.snapshot,
            [],
            settle_timeout=args.settle_timeout,
            sleep=sleep,
        )
    checks = probe_checks + report.checks

    slo = slo_verdict((r.path, r.status, r.seconds) for r in results_before_cleanup)
    cleanup_failures = 0
    if not args.keep:
        cleanup_failures = cleanup(client, sorted(tracker.accepted()), args.concurrency)
        if cleanup_failures:
            checks.append(Check("cleanup", False, f"{cleanup_failures} deletes failed", "warn"))

    invariants_ok = all(c.ok or c.level == "warn" for c in checks)
    slo_reported = slo["met"] is not None
    ok = invariants_ok and slo_reported and not (args.strict_slo and slo["met"] is False)
    throughput = len(load_results) / load_seconds if load_seconds else 0.0
    summary = {
        "run_id": run_id,
        "prefix": prefix,
        "base_url": args.base_url,
        "jobs_requested": args.jobs,
        "jobs_accepted": len(tracker.accepted()),
        "concurrency": args.concurrency,
        "load_seconds": round(load_seconds, 3),
        "throughput_jobs_per_second": round(throughput, 2),
        "completion": {
            "done": completion.done,
            "pending": completion.pending,
            "seconds": round(completion.seconds, 1),
        },
        "latency_ms": latency_summary(r.seconds for r in load_results),
        "status_counts": status_counts(results_before_cleanup),
        "slo": slo,
        "checks": checks_as_dicts(checks),
        "strict_slo": args.strict_slo,
        "ok": ok,
    }
    say()
    say(render_summary(summary, args))
    say()
    say(render_checks(checks))
    say()
    say(f"RESULT: {'PASS' if ok else 'FAIL'}")
    return (EXIT_OK if ok else EXIT_FAILED), summary


def render_summary(summary: dict, args: argparse.Namespace) -> str:
    lat, slo = summary["latency_ms"], summary["slo"]
    if slo["met"] is None:
        verdict = "NO DATA"
    elif slo["met"]:
        verdict = "MET"
    else:
        verdict = "MISSED" + (" (warning)" if not args.strict_slo else "")
    ratio = "-" if slo["ratio"] is None else f"{slo['ratio'] * 100:.2f}%"
    counts = " ".join(f"{k}:{v}" for k, v in summary["status_counts"].items())
    rows = [
        ["jobs accepted", f"{summary['jobs_accepted']} (asked for {summary['jobs_requested']})"],
        [
            "throughput",
            f"{summary['throughput_jobs_per_second']} jobs/s over {summary['load_seconds']} s",
        ],
        [
            "latency of POST /jobs",
            f"p50 {lat['p50_ms']} ms, p95 {lat['p95_ms']} ms, p99 {lat['p99_ms']} ms",
        ],
        ["status counts", counts],
        [
            "latency SLO",
            f"{SLO_TARGET * 100:.0f}% under {int(SLO_THRESHOLD_SECONDS * 1000)} ms: {verdict} "
            f"({ratio} of {slo['requests']} requests)",
        ],
        [
            "jobs finished",
            f"{'all' if summary['completion']['done'] else 'NOT all'} "
            f"({summary['completion']['pending']} pending) "
            f"after {summary['completion']['seconds']} s",
        ],
    ]
    return render_table(["stress run " + summary["run_id"], ""], rows)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    kube = Kube(args.namespace, args.context)
    token = auth.resolve_token(args, kube)
    client = ApiClient(args.base_url, args.host, args.request_timeout, token=token)
    code, summary = run(
        args, client, kube, lambda: cluster_artifacts(kube, namespace=args.storage_namespace)
    )
    if summary:
        path = write_json(args.summary, summary)
        print(f"summary written to {path}")
    return code


if __name__ == "__main__":
    with contextlib.suppress(BrokenPipeError):
        sys.exit(main())
