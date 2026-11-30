import pytest
from kubernetes.client.exceptions import ApiException


# ---------------------------------------------------------------------------- delete
def test_delete_removes_the_job(cluster):
    cluster.add_job("job-123")
    result = cluster.run("delete", "job-123")
    assert result.exit_code == 0
    assert result.stdout == "Job job-123 deleted\n"
    assert cluster.batch.jobs == {}
    assert cluster.api.requests[0][:2] == ("DELETE", "http://jobs.localtest.me/jobs/job-123")


def test_delete_of_an_unknown_job_fails_in_one_line(cluster):
    result = cluster.run("delete", "job-123")
    assert result.exit_code == 1
    assert result.stderr == "Error: job job-123 not found\n"


def test_delete_leaves_jobs_the_platform_does_not_manage(cluster):
    cluster.add_job("foreign")
    cluster.batch.jobs["foreign"].metadata.labels = {}
    result = cluster.run("delete", "foreign")
    assert result.exit_code == 1
    assert "foreign" in cluster.batch.jobs


# ---------------------------------------------------------------------------- logs
def test_logs_prints_the_log_of_the_newest_pod(cluster):
    cluster.add_job("job-123")
    cluster.add_pod("job-123", "job-123-a", phase="Succeeded")
    cluster.core.logs["job-123-a"] = "hello\nworld\n"
    result = cluster.run("logs", "job-123")
    assert result.exit_code == 0
    assert result.stdout == "hello\nworld\n"


def test_logs_follow_waits_for_the_pod_and_streams(cluster):
    cluster.add_job("job-123")
    cluster.add_pod("job-123", "job-123-a", phase="Pending")
    cluster.core.logs["job-123-a"] = "started\n"
    cluster.core.schedule_phase("job-123-a", "Running")
    result = cluster.run("logs", "-f", "job-123")
    assert result.exit_code == 0
    assert result.stdout == "started\n"


def test_logs_of_a_pod_that_has_not_started_explains_why(cluster):
    cluster.add_job("job-123")
    cluster.add_pod("job-123", "job-123-a", phase="Pending")
    result = cluster.run("logs", "job-123")
    assert result.exit_code == 1
    assert result.stderr == "Error: pod job-123-a has not started yet\n"


def test_logs_without_a_pod_says_so(cluster):
    cluster.add_job("job-123")
    result = cluster.run("logs", "job-123")
    assert result.exit_code == 1
    assert result.stderr == "Error: no pods found for job job-123\n"


def test_logs_of_an_unknown_job_fails_in_one_line(cluster):
    result = cluster.run("logs", "nope")
    assert result.exit_code == 1
    assert result.stderr == "Error: job nope not found\n"


def test_logs_without_permission_for_pod_logs_fails_in_one_line(cluster):
    cluster.add_job("job-123")
    cluster.add_pod("job-123", "job-123-a", phase="Succeeded")

    def forbidden(*args, **kwargs):
        raise ApiException(status=403, reason="Forbidden")

    cluster.core.read_namespaced_pod_log = forbidden
    result = cluster.run("logs", "job-123")
    assert result.exit_code == 1
    assert result.stderr == "Error: kubernetes API error 403: Forbidden\n"


def test_logs_stops_quietly_on_ctrl_c(cluster):
    cluster.add_job("job-123")

    def interrupted(name, follow=False):
        yield "first"
        raise KeyboardInterrupt

    cluster.k8s.pod_logs = interrupted
    result = cluster.run("logs", "-f", "job-123")
    assert result.exit_code == 130
    assert result.stdout == "first\n"
    assert result.stderr == ""


# ---------------------------------------------------------------------------- wait
def test_wait_returns_0_for_a_completed_job(cluster):
    cluster.add_job("job-123")
    cluster.batch.finish("job-123")
    result = cluster.run("wait", "job-123")
    assert result.exit_code == 0
    assert result.stdout == "Job job-123 completed\n"
    assert cluster.sleeps == []


def test_wait_returns_1_for_a_failed_job(cluster):
    cluster.add_job("job-123")
    cluster.fail_job("job-123")
    result = cluster.run("wait", "job-123")
    assert result.exit_code == 1
    assert result.stdout == "Job job-123 failed\n"


def test_wait_polls_every_two_seconds_until_the_job_finishes(cluster):
    cluster.add_job("job-123")
    cluster.on_sleep = lambda count: cluster.batch.finish("job-123") if count == 3 else None
    result = cluster.run("wait", "job-123")
    assert result.exit_code == 0
    assert cluster.sleeps == [2.0, 2.0, 2.0]


def test_wait_times_out_with_exit_code_2(cluster):
    cluster.add_job("job-123")
    cluster.batch.set_running("job-123")
    result = cluster.run("wait", "job-123", "--timeout", "5")
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr == "Error: timed out after 5s waiting for job job-123 (Running)\n"
    assert cluster.sleeps == [2.0, 2.0, 1.0]


def test_wait_with_timeout_zero_checks_once(cluster):
    cluster.add_job("job-123")
    result = cluster.run("wait", "job-123", "--timeout", "0")
    assert result.exit_code == 2
    assert cluster.sleeps == []


def test_wait_finishing_just_before_the_timeout_wins(cluster):
    cluster.add_job("job-123")
    cluster.on_sleep = lambda count: cluster.batch.finish("job-123") if count == 3 else None
    assert cluster.run("wait", "job-123", "--timeout", "5").exit_code == 0


def test_wait_rejects_a_negative_timeout(cluster):
    assert cluster.run("wait", "job-123", "--timeout", "-1").exit_code == 2


@pytest.mark.parametrize("name", ["nope", "Not_Valid"])
def test_wait_for_an_unknown_job_fails_with_exit_code_1(cluster, name):
    result = cluster.run("wait", name)
    assert result.exit_code == 1
    assert result.stderr == f"Error: job {name} not found\n"


def test_wait_stops_with_exit_code_1_when_the_cluster_goes_away(cluster):
    cluster.add_job("job-123")

    def outage(count):
        cluster.batch.fail = ConnectionRefusedError("refused")

    cluster.on_sleep = outage
    result = cluster.run("wait", "job-123")
    assert result.exit_code == 1
    assert result.stderr.startswith("Error: Kubernetes unavailable: ")
