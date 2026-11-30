import json
from datetime import timedelta

import pytest
from kubernetes.client.exceptions import ApiException


def failed_oom_job(cluster):
    """Assignment example: job-123 failed with OOMKilled after 3 restarts."""
    cluster.add_job("job-123", "stress --vm 1")
    cluster.add_pod(
        "job-123",
        "job-123-x72ks",
        node="worker-02",
        phase="Failed",
        restarts=3,
        terminated="OOMKilled",
        exit_code=137,
        message="out of memory",
    )
    cluster.fail_job("job-123", "BackoffLimitExceeded")


def test_inspect_starts_with_the_six_assignment_lines(cluster):
    failed_oom_job(cluster)
    result = cluster.run("inspect", "job-123")
    assert result.exit_code == 0
    assert result.stdout.splitlines()[:6] == [
        "Job: job-123",
        "Status: Failed",
        "Pod: job-123-x72ks",
        "Node: worker-02",
        "Restarts: 3",
        "Reason: OOMKilled",
    ]


def test_inspect_adds_the_detail_lines_after_the_six(cluster):
    failed_oom_job(cluster)
    cluster.add_event(
        "job-123-x72ks",
        "OOMKilling",
        "Memory limit reached",
        type="Warning",
        age=timedelta(minutes=1),
    )
    lines = cluster.run("inspect", "job-123").stdout.splitlines()
    assert lines[6:12] == [
        "Attempts: 1",
        "Exit code: 137",
        "Message: out of memory",
        "Started: 2026-11-27T11:59:00Z",
        "Finished: 2026-11-27T12:00:00Z",
        "Command: stress --vm 1",
    ]
    assert lines[12:] == [
        "Events:",
        "  TYPE      REASON       AGE   MESSAGE",
        "  Warning   OOMKilling   1m    Memory limit reached",
    ]


def test_inspect_without_a_pod_shows_a_pending_job(cluster):
    cluster.add_job("job-123")
    result = cluster.run("inspect", "job-123")
    assert result.exit_code == 0
    assert result.stdout.splitlines() == [
        "Job: job-123",
        "Status: Pending",
        "Pod: -",
        "Node: -",
        "Restarts: 0",
        "Reason: -",
        "Attempts: 0",
        "Exit code: -",
        "Message: -",
        "Started: -",
        "Finished: -",
        "Command: sleep 60",
        "Events: -",
    ]


def test_inspect_without_a_pod_reads_the_events_of_the_job(cluster):
    cluster.add_job("job-123")
    cluster.add_event("job-123", "FailedCreate", "exceeded quota: pods", type="Warning")
    assert (
        "  Warning   FailedCreate   1m    exceeded quota: pods"
        in cluster.run("inspect", "job-123").stdout.splitlines()
    )


def test_inspect_shows_the_newest_pod_and_sums_restarts_over_all_pods(cluster):
    cluster.add_job("job-123")
    cluster.add_pod(
        "job-123", "job-123-old", node="worker-01", phase="Failed", restarts=2,
        terminated="Error", exit_code=1, age=timedelta(minutes=5),
    )  # fmt: skip
    cluster.add_pod(
        "job-123", "job-123-new", node="worker-02", phase="Running", restarts=1,
        age=timedelta(minutes=1),
    )  # fmt: skip
    lines = cluster.run("inspect", "job-123").stdout.splitlines()
    assert lines[2:5] == ["Pod: job-123-new", "Node: worker-02", "Restarts: 3"]
    assert lines[5] == "Reason: -"
    assert "Attempts: 2" in lines


def test_inspect_reads_the_exit_code_from_the_last_state_after_a_restart(cluster):
    cluster.add_job("job-123")
    cluster.add_pod(
        "job-123", "job-123-a", restarts=1, last_terminated="Error", waiting="CrashLoopBackOff"
    )
    lines = cluster.run("inspect", "job-123").stdout.splitlines()
    assert lines[5] == "Reason: Error"
    assert "Exit code: 1" in lines


def test_inspect_shows_only_the_five_most_recent_events_oldest_first(cluster):
    cluster.add_job("job-123")
    cluster.add_pod("job-123", "job-123-a")
    for minutes in range(1, 8):
        cluster.add_event(
            "job-123-a", f"Reason{minutes}", f"message {minutes}", age=timedelta(minutes=minutes)
        )
    rows = cluster.run("inspect", "job-123").stdout.splitlines()[14:]
    assert [row.split()[1] for row in rows] == [
        "Reason5",
        "Reason4",
        "Reason3",
        "Reason2",
        "Reason1",
    ]


def test_inspect_prints_a_multiline_message_on_one_line(cluster):
    cluster.add_job("job-123")
    cluster.add_pod(
        "job-123",
        "job-123-a",
        phase="Failed",
        terminated="Error",
        exit_code=2,
        message="boom\nsecond line\n",
    )
    assert "Message: boom second line" in cluster.run("inspect", "job-123").stdout.splitlines()


def test_inspect_json_has_every_field(cluster):
    failed_oom_job(cluster)
    cluster.add_event("job-123-x72ks", "OOMKilling", "Memory limit reached", type="Warning")
    data = json.loads(cluster.run("inspect", "job-123", "-o", "json").stdout)
    assert data["name"] == "job-123"
    assert data["status"] == "Failed"
    assert data["pod"] == "job-123-x72ks"
    assert data["node"] == "worker-02"
    assert data["restarts"] == 3
    assert data["reason"] == "OOMKilled"
    assert data["attempts"] == 1
    assert data["exitCode"] == 137
    assert data["message"] == "out of memory"
    assert data["command"] == "stress --vm 1"
    assert data["startTime"] == "2026-11-27T11:59:00Z"
    assert data["completionTime"] == "2026-11-27T12:00:00Z"
    assert data["events"] == [
        {
            "type": "Warning",
            "reason": "OOMKilling",
            "message": "Memory limit reached",
            "count": 1,
            "time": "2026-11-27T11:59:00Z",
        }
    ]


def test_inspect_json_uses_null_where_text_uses_a_dash(cluster):
    cluster.add_job("job-123")
    data = json.loads(cluster.run("inspect", "job-123", "-o", "json").stdout)
    assert data["pod"] is None
    assert data["node"] is None
    assert data["reason"] is None
    assert data["exitCode"] is None
    assert data["attempts"] == 0
    assert data["events"] == []


@pytest.mark.parametrize("name", ["nope", "Not_Valid", "a" * 64, "a/b"])
def test_inspect_of_an_unknown_job_fails_in_one_line(cluster, name):
    result = cluster.run("inspect", name)
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == f"Error: job {name} not found\n"


def test_inspect_ignores_a_job_the_platform_does_not_manage(cluster):
    cluster.add_job("foreign")
    cluster.batch.jobs["foreign"].metadata.labels = {}
    result = cluster.run("inspect", "foreign")
    assert result.exit_code == 1
    assert result.stderr == "Error: job foreign not found\n"


def test_inspect_with_the_cluster_down_fails_in_one_line(cluster):
    cluster.batch.fail = ConnectionRefusedError("connection refused")
    result = cluster.run("inspect", "job-123")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Error: Kubernetes unavailable: kubernetes API unreachable: connection refused\n"
    )


def test_inspect_survives_missing_permission_to_read_events(cluster):
    failed_oom_job(cluster)

    def forbidden(*args, **kwargs):
        raise ApiException(status=403, reason="Forbidden")

    cluster.core.list_namespaced_event = forbidden
    result = cluster.run("inspect", "job-123")
    assert result.exit_code == 0
    assert result.stdout.splitlines()[5] == "Reason: OOMKilled"
    assert result.stdout.splitlines()[-1] == "Events: -"
    assert result.stderr == "warning: could not read events: kubernetes API error 403: Forbidden\n"


def test_collect_reads_the_job_after_the_pods():
    # The Job controller lags the pod. Reading the Job last keeps both views close.
    from types import SimpleNamespace

    from kjob.inspect_data import collect

    calls = []

    class Stub:
        def get_job(self, name):
            calls.append("job")
            return SimpleNamespace(
                metadata=SimpleNamespace(
                    name=name, uid="u", creation_timestamp=None, annotations={}
                ),
                spec=SimpleNamespace(template=None),
                status=SimpleNamespace(
                    conditions=[],
                    active=0,
                    succeeded=0,
                    failed=0,
                    start_time=None,
                    completion_time=None,
                ),
            )

        def list_pods(self, name):
            calls.append("pods")
            return []

        def list_events(self, name):
            return []

    try:
        collect(Stub(), "j")
    except Exception:  # to_info needs a fuller Job. The call order is what matters here.
        pass
    assert calls[:3] == ["job", "pods", "job"]
