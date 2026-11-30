from datetime import timedelta

import pytest


def reason_line(cluster):
    return cluster.run("inspect", "job-123").stdout.splitlines()[5]


def test_oom_killed_pod(cluster):
    cluster.add_job("job-123")
    cluster.add_pod("job-123", "p1", phase="Failed", terminated="OOMKilled", exit_code=137)
    cluster.fail_job("job-123", "BackoffLimitExceeded")
    assert reason_line(cluster) == "Reason: OOMKilled"


def test_image_pull_back_off_while_the_pod_waits(cluster):
    cluster.add_job("job-123")
    cluster.add_pod("job-123", "p1", phase="Pending", waiting="ImagePullBackOff")
    assert reason_line(cluster) == "Reason: ImagePullBackOff"


@pytest.mark.parametrize("reason", ["DeadlineExceeded", "BackoffLimitExceeded"])
def test_job_condition_reason_when_the_pod_has_none(cluster, reason):
    cluster.add_job("job-123")
    cluster.fail_job("job-123", reason)
    assert reason_line(cluster) == f"Reason: {reason}"


def test_a_job_without_any_reason_shows_a_dash(cluster):
    cluster.add_job("job-123")
    cluster.add_pod("job-123", "p1")
    assert reason_line(cluster) == "Reason: -"


def test_the_reason_comes_from_the_newest_pod(cluster):
    cluster.add_job("job-123")
    cluster.add_pod(
        "job-123", "old", phase="Failed", terminated="OOMKilled", age=timedelta(minutes=5)
    )
    cluster.add_pod("job-123", "new", phase="Failed", terminated="Error", age=timedelta(minutes=1))
    assert reason_line(cluster) == "Reason: Error"
