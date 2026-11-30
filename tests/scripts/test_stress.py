import contextlib
import io
import json

import stress
from harness import running_sim
from lib.api import ApiClient


def args_for(tmp_path, **overrides):
    argv = [
        "--jobs",
        "30",
        "--concurrency",
        "10",
        "--duplicates",
        "8",
        "--command",
        "echo hi",
        "--wait-timeout",
        "30",
        "--settle-timeout",
        "20",
        "--summary",
        str(tmp_path / "s.json"),
    ]
    for key, value in overrides.items():
        argv += [f"--{key.replace('_', '-')}"] + ([] if value is True else [str(value)])
    return stress.build_parser().parse_args(argv)


def run_stress(sim, args):
    client = ApiClient(sim.base_url, host=None)
    out = io.StringIO()
    code, summary = stress.run(
        args, client, sim.kube, lambda: contextlib.nullcontext(sim.artifacts), out=out
    )
    return code, summary, out.getvalue()


def test_a_healthy_run_passes_every_invariant_and_writes_the_summary(tmp_path):
    with running_sim(job_seconds=0.2) as sim:
        code, summary, text = run_stress(sim, args_for(tmp_path))
        assert code == 0, text
        assert summary["jobs_accepted"] == 31  # 30 unique jobs and the duplicate-test job
        assert summary["completion"]["done"]
        assert {c["result"] for c in summary["checks"]} <= {"PASS", "WARN"}
        assert summary["slo"]["met"] is True
        assert summary["status_counts"]["201"] == 31
        assert summary["status_counts"]["200"] == 7  # eight identical requests, one created
        assert summary["status_counts"]["409"] == 1 and summary["status_counts"]["400"] == 1
        assert "RESULT: PASS" in text and "latency SLO" in text and "p99" in text
        assert len(sim.artifacts.objects) == 31
        assert sim.kube.list_jobs() == []  # cleaned up through the API


def test_keep_leaves_the_jobs_in_place(tmp_path):
    with running_sim(job_seconds=0.1) as sim:
        code, _, _ = run_stress(sim, args_for(tmp_path, keep=True, jobs=5))
        assert code == 0
        assert len(sim.kube.list_jobs()) == 6


def test_failed_jobs_get_artifacts_with_status_failed(tmp_path):
    with running_sim(job_seconds=0.1) as sim:
        code, summary, _ = run_stress(sim, args_for(tmp_path, jobs=4, command="exit 1"))
        assert code == 0
        assert {d["status"] for d in sim.artifacts.objects.values()} == {"Failed"}


def test_a_missing_artifact_fails_the_run(tmp_path):
    with running_sim(job_seconds=0.1) as sim:
        original = sim.artifacts.put_result
        sim.artifacts.put_result = lambda name, uid, payload: (
            f"{name}/{uid}/result.json" if name.endswith("00003") else original(name, uid, payload)
        )
        code, summary, text = run_stress(sim, args_for(tmp_path, jobs=5, settle_timeout=3))
        assert code == 1
        failed = [c["name"] for c in summary["checks"] if c["result"] == "FAIL"]
        assert "artifact_present" in failed
        assert "RESULT: FAIL" in text


def test_an_unfinished_job_fails_the_run(tmp_path):
    with running_sim(job_seconds=60) as sim:
        code, summary, _ = run_stress(
            sim, args_for(tmp_path, jobs=3, wait_timeout=1, settle_timeout=1)
        )
        assert code == 1
        assert summary["completion"]["done"] is False


def test_a_slo_miss_is_a_warning_unless_strict(tmp_path):
    with running_sim(job_seconds=0.1) as sim:
        original = ApiClient.create_job

        def slow(self, name, command, phase="load"):
            result = original(self, name, command, phase)
            result.seconds = 0.9
            return result

        ApiClient.create_job = slow
        try:
            code, summary, text = run_stress(sim, args_for(tmp_path, jobs=4, keep=True))
            assert code == 0 and summary["slo"]["met"] is False
            assert "MISSED (warning)" in text
            code, summary, text = run_stress(
                sim, args_for(tmp_path, jobs=4, keep=True, strict_slo=True)
            )
            assert code == 1 and "MISSED" in text
        finally:
            ApiClient.create_job = original


def test_an_unreachable_api_is_a_setup_error(tmp_path):
    with running_sim() as sim:
        args = args_for(tmp_path)
        out = io.StringIO()
        code, summary = stress.run(
            args,
            ApiClient("http://127.0.0.1:1", host=None, timeout=1),
            sim.kube,
            lambda: contextlib.nullcontext(sim.artifacts),
            out=out,
        )
        assert code == 2 and summary == {}
        assert "setup error" in out.getvalue()


def test_main_writes_the_json_file(tmp_path, monkeypatch):
    with running_sim(job_seconds=0.1) as sim:
        monkeypatch.setattr(stress, "Kube", lambda ns, ctx: sim.kube)
        monkeypatch.setattr(
            stress,
            "cluster_artifacts",
            lambda kube, namespace: contextlib.nullcontext(sim.artifacts),
        )
        tokens = []

        def client(url, host, timeout, token=None):
            tokens.append(token)
            return ApiClient(url, None, timeout, token=token)

        monkeypatch.setattr(stress, "ApiClient", client)
        path = tmp_path / "out" / "summary.json"
        monkeypatch.delenv("KJOB_TOKEN", raising=False)
        code = stress.main(
            [
                "--base-url",
                sim.base_url,
                "--jobs",
                "4",
                "--duplicates",
                "4",
                "--command",
                "echo hi",
                "--summary",
                str(path),
            ]
        )
        assert code == 0
        data = json.loads(path.read_text())
        assert data["ok"] is True and data["jobs_accepted"] == 5
        # Without --token, main gets a fresh token of the demo user.
        assert tokens == ["harness-token"]
        assert ("create_token", "demo", "jobplatform-users") in sim.kube.calls
