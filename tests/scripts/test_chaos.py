import contextlib
import random

import chaos
import pytest
from harness import HELD, MANIFEST, running_sim
from lib.api import ApiClient
from lib.kube import Completed, Docker, KubeError, PodInfo


def parse(*extra):
    return chaos.build_parser().parse_args(
        [
            "--grace",
            "1",
            "--cooldown",
            "0.5",
            "--s3-hold",
            "2",
            "--apiserver-hold",
            "4",
            "--rate",
            "10",
            "--warmup-jobs",
            "3",
            "--command",
            "echo hi",
            "--recover-timeout",
            "10",
            "--wait-timeout",
            "30",
            "--settle-timeout",
            "20",
            *extra,
        ]
    )


# ---------------------------------------------------------------------- ordering with stubs
class RecordingKube:
    def __init__(self):
        self.calls = []
        self.pods = [PodInfo("api-1", True, False), PodInfo("api-2", True, False)]

    def api_pods(self):
        self.calls.append("api_pods")
        return list(self.pods)

    def delete_pod(self, pod):
        self.calls.append(f"delete_pod {pod}")
        self.pods = [PodInfo(f"{pod}-new", True, False) if p.name == pod else p for p in self.pods]

    def replicas(self, target, namespace=None):
        return 1

    def scale(self, target, replicas, namespace=None):
        self.calls.append(f"scale {target} {replicas}")

    def rollout_restart(self, target):
        self.calls.append(f"restart {target}")

    def rollout_status(self, target, timeout, namespace=None):
        self.calls.append(f"status {target}")

    def list_jobs(self):
        return []

    def pod_metrics(self, pod):
        return ""

    def api_ready(self):
        return True


class StubLoad:
    def __init__(self, events):
        self.events = events

    def start(self):
        self.events.append("stub:start")

    def stop(self):
        self.events.append("stub:stop")

    def wait_for_accepted(self, count, timeout):
        return True


def run_stubbed(scenario, kube, docker=None, **kw):
    args = parse()
    events = []
    result = chaos.run_scenario(
        scenario,
        args,
        ApiClient("http://127.0.0.1:1", None, 1),
        kube,
        docker or Docker(lambda a, t: Completed(0)),
        lambda: contextlib.nullcontext(type("S", (), {"list_keys": lambda s, p="": []})()),
        sleep=lambda s: None,
        load_factory=lambda: StubLoad(events),
        rng=random.Random(1),
        say=lambda text: None,
        **kw,
    )
    return result, events


def test_pod_kill_order_is_load_fault_recovery_stop_wait_verify():
    kube = RecordingKube()
    result, stub_events = run_stubbed(chaos.PodKill(), kube)
    assert [e.split(" ")[0] for e in result.summary["events"]] == [
        "load:start",
        "fault:begin",
        "fault:delete_pod",
        "fault:end",
        "fault:recovered",
        "load:stop",
        "wait:completion",
        "verify",
    ]
    assert stub_events == ["stub:start", "stub:stop"]
    assert [c for c in kube.calls if c.startswith("delete_pod")] == ["delete_pod api-1"]
    assert result.ok, result.checks


def test_pod_kill_needs_two_ready_pods():
    kube = RecordingKube()
    kube.pods = kube.pods[:1]
    result, _ = run_stubbed(chaos.PodKill(), kube)
    assert not result.ok
    assert "need 2 ready API pods" in [c for c in result.checks if c.name == "recovered"][0].detail


def test_rolling_restart_restarts_then_waits_for_the_rollout():
    kube = RecordingKube()
    result, _ = run_stubbed(chaos.RollingRestart(), kube)
    assert [c for c in kube.calls if c != "api_pods"] == [
        "restart deploy/job-api",
        "status deploy/job-api",
    ]
    assert result.ok


def test_s3_outage_scales_down_holds_and_scales_back_up():
    kube = RecordingKube()
    result, _ = run_stubbed(chaos.S3Outage(), kube)
    assert [c for c in kube.calls if c.startswith(("scale", "status"))] == [
        "scale deploy/seaweedfs 0",
        "scale deploy/seaweedfs 1",
        "status deploy/seaweedfs",
    ]
    assert result.summary["windows"][0]["tolerates_http_errors"] is False


def test_s3_outage_scales_back_up_when_interrupted():
    kube = RecordingKube()
    args = parse()

    def interrupted(_):
        raise KeyboardInterrupt

    ctx = chaos.Context(args, None, kube, None, None, {}, sleep=interrupted)
    with pytest.raises(KeyboardInterrupt):
        chaos.S3Outage().inject(ctx)
    assert kube.calls[-1] == "scale deploy/seaweedfs 1"


def docker_stub(fail_out=False):
    calls = []

    def runner(args, timeout):
        calls.append(args[3:])
        return Completed(0)

    return Docker(runner), calls


RESTORE = ["sh", "-c", f"if [ -f {HELD} ]; then mv {HELD} {MANIFEST}; fi"]


def test_apiserver_outage_restores_first_moves_out_and_restores_again():
    docker, calls = docker_stub()
    kube = RecordingKube()
    pods = kube.api_pods
    state = {"calls": 0}

    def api_pods():
        state["calls"] += 1
        if state["calls"] == 1:  # The first call falls inside the outage.
            raise KubeError("connection refused")
        return pods()

    kube.api_pods = api_pods
    kube.pod_metrics = lambda pod: "k8s_api_reachable 1.0\n"
    ctx = chaos.Context(parse(), None, kube, docker, None, {}, sleep=lambda s: None)
    chaos.ApiserverOutage().inject(ctx)
    assert calls == [RESTORE, ["mv", MANIFEST, HELD], RESTORE]
    assert ctx.info["kubectl_failed_during_outage"] is True
    assert ctx.windows[0].label == "apiserver-outage"


def test_apiserver_outage_restores_the_manifest_on_ctrl_c():
    docker, calls = docker_stub()
    state = {"n": 0}

    def sleep(_):
        state["n"] += 1
        raise KeyboardInterrupt

    ctx = chaos.Context(parse(), None, RecordingKube(), docker, None, {}, sleep=sleep)
    with pytest.raises(KeyboardInterrupt):
        chaos.ApiserverOutage().inject(ctx)
    assert calls[-1] == RESTORE
    assert ctx.windows and ctx.windows[0].label == "apiserver-outage"


def test_apiserver_restore_retries_when_ctrl_c_hits_the_restore_itself():
    calls = []

    def runner(args, timeout):
        calls.append(args[3:])
        if len(calls) == 1:
            raise KeyboardInterrupt
        return Completed(0)

    ctx = chaos.Context(parse(), None, RecordingKube(), Docker(runner), None, {})
    chaos.ApiserverOutage._restore(ctx, "jobplatform-control-plane")
    assert calls == [RESTORE, RESTORE]


def test_apiserver_restore_failure_prints_the_manual_command(capsys, monkeypatch):
    monkeypatch.setattr(chaos.time, "sleep", lambda s: None)
    docker = Docker(lambda a, t: Completed(1, "", "no such container"))
    ctx = chaos.Context(parse(), None, RecordingKube(), docker, None, {})
    chaos.ApiserverOutage._restore(ctx, "jobplatform-control-plane")
    assert f"docker exec jobplatform-control-plane mv {HELD} {MANIFEST}" in capsys.readouterr().err


def test_the_apiserver_scenario_is_opt_in():
    with pytest.raises(SystemExit, match="opt-in"):
        chaos.select_scenarios(parse("--scenario", "apiserver-outage"))
    assert chaos.select_scenarios(parse()) == ["pod-kill", "rolling-restart", "s3-outage"]
    assert chaos.select_scenarios(parse("--include-apiserver-outage"))[-1] == "apiserver-outage"
    assert chaos.select_scenarios(parse("--scenario", "s3-outage")) == ["s3-outage"]


# ---------------------------------------------------------------------- real API, fake cluster
def run_on_sim(sim, scenario, *extra):
    result = chaos.run_scenario(
        scenario,
        parse(*extra),
        ApiClient(sim.base_url, None, 5),
        sim.kube,
        sim.docker,
        lambda: contextlib.nullcontext(sim.artifacts),
        say=lambda text: None,
    )
    return result


def failed(result):
    return [(c.name, c.detail) for c in result.checks if not c.ok and c.level == "error"]


def test_pod_kill_against_the_real_api():
    with running_sim(job_seconds=0.3) as sim:
        result = run_on_sim(sim, chaos.PodKill())
        assert failed(result) == []
        assert result.summary["info"]["killed_pod"].startswith("job-api-sim-")
        assert result.summary["jobs_accepted"] >= 5


def test_rolling_restart_against_the_real_api():
    with running_sim(job_seconds=0.3) as sim:
        assert failed(run_on_sim(sim, chaos.RollingRestart())) == []
        assert ("rollout_restart", "deploy/job-api") in sim.kube.calls


def test_s3_outage_delays_artifacts_but_none_is_lost():
    with running_sim(job_seconds=0.3) as sim:
        result = run_on_sim(sim, chaos.S3Outage())
        assert failed(result) == []
        assert sim.artifacts.put_calls > len(
            sim.artifacts.objects
        )  # uploads failed and were retried
        felt = [c for c in result.checks if c.name == "s3_outage_was_felt"][0]
        assert felt.ok, felt.detail
        assert result.summary["status_counts"].get("500") is None


def test_apiserver_outage_gives_503_with_retry_after_and_a_healthy_probe():
    with running_sim(job_seconds=0.3) as sim:
        result = run_on_sim(sim, chaos.ApiserverOutage())
        assert failed(result) == []
        checks = {c.name: c for c in result.checks}
        assert "503" in checks["outage_503_with_retry_after"].detail
        assert result.summary["info"]["kubectl_failed_during_outage"] is True
        assert sim.docker.held is False and sim.batch.fail is None
        assert result.summary["status_counts"]["503"] > 0
        assert "500" not in result.summary["status_counts"]


def test_a_broken_api_is_caught_by_the_chaos_run():
    """A 500 during the fault must fail the verdict."""
    with running_sim(job_seconds=0.3) as sim:
        original = sim.kube.rollout_restart

        def restart_and_break(target):
            original(target)
            sim.batch.fail = RuntimeError("boom")  # the API turns this into a 500

        sim.kube.rollout_restart = restart_and_break
        result = run_on_sim(
            sim, chaos.RollingRestart(), "--settle-timeout", "3", "--wait-timeout", "5"
        )
        sim.batch.fail = None
        assert any(name == "http_statuses" for name, _ in failed(result))


def test_main_prints_a_verdict_table_and_writes_json(tmp_path, capsys):
    with running_sim(job_seconds=0.2) as sim:
        deps = {
            "kube": sim.kube,
            "docker": sim.docker,
            "client": lambda: ApiClient(sim.base_url, None, 5),
            "open_artifacts": lambda: contextlib.nullcontext(sim.artifacts),
        }
        summary = tmp_path / "chaos.json"
        code = chaos.main(
            [
                "--grace",
                "1",
                "--cooldown",
                "0.5",
                "--rate",
                "10",
                "--warmup-jobs",
                "3",
                "--command",
                "echo hi",
                "--scenario",
                "rolling-restart",
                "--summary",
                str(summary),
            ],
            deps,
        )
        out = capsys.readouterr().out
        assert code == 0, out
        assert "scenario" in out and "rolling-restart" in out and "PASS" in out
        assert "RESULT: PASS" in out
        assert summary.exists()


def test_main_stops_with_exit_2_when_the_api_is_down(capsys):
    deps = {"kube": RecordingKube(), "client": lambda: ApiClient("http://127.0.0.1:1", None, 1)}
    assert chaos.main(["--scenario", "pod-kill"], deps) == 2
    assert "setup error" in capsys.readouterr().out


def test_apiserver_outage_waits_until_the_api_pods_reach_kubernetes_again():
    """Host kubectl recovers first. Pods reach the API server later, via the Service."""
    docker, _ = docker_stub()
    kube = RecordingKube()
    answers = iter(["k8s_api_reachable 0.0\n"] * 6 + ["k8s_api_reachable 1.0\n"] * 10)
    reads = []

    def pod_metrics(pod):
        reads.append(pod)
        return next(answers)

    kube.pod_metrics = pod_metrics
    ctx = chaos.Context(parse(), None, kube, docker, None, {}, sleep=lambda s: None)
    chaos.ApiserverOutage().inject(ctx)
    assert len(reads) >= 7  # It kept reading until every pod reported 1.
    assert "fault:pods reach the Kubernetes API" in ctx.events


def test_pods_reach_kubernetes_needs_every_ready_pod():
    kube = RecordingKube()
    values = {"api-1": "k8s_api_reachable 1.0\n", "api-2": "k8s_api_reachable 0.0\n"}
    kube.pod_metrics = lambda pod: values[pod]
    assert chaos.pods_reach_kubernetes(kube) is False
    values["api-2"] = "# HELP x\nk8s_api_reachable 1.0\n"
    assert chaos.pods_reach_kubernetes(kube) is True
