"""Reason line order: terminated, last terminated, waiting, Job condition, else '-'."""

import pytest
from kubernetes import client

from kjob.inspect_data import job_reason, pod_reason


def container(terminated=None, last=None, waiting=None):
    def state(**kwargs):
        return client.V1ContainerState(**kwargs)

    return client.V1ContainerStatus(
        name="job",
        image="busybox",
        image_id="",
        ready=False,
        restart_count=0,
        state=state(
            terminated=client.V1ContainerStateTerminated(exit_code=1, reason=terminated)
            if terminated
            else None,
            waiting=client.V1ContainerStateWaiting(reason=waiting) if waiting else None,
        ),
        last_state=state(
            terminated=client.V1ContainerStateTerminated(exit_code=1, reason=last) if last else None
        ),
    )


def pod_with(*containers):
    return client.V1Pod(
        metadata=client.V1ObjectMeta(name="p"),
        status=client.V1PodStatus(container_statuses=list(containers)),
    )


def job_with(reason, type="Failed", status="True"):
    conditions = [client.V1JobCondition(type=type, status=status, reason=reason)]
    return client.V1Job(
        metadata=client.V1ObjectMeta(name="j"), status=client.V1JobStatus(conditions=conditions)
    )


NO_JOB_REASON = job_with(None)


def test_terminated_reason_comes_first():
    pod = pod_with(container(terminated="OOMKilled", last="Error", waiting="ImagePullBackOff"))
    assert pod_reason(pod, job_with("DeadlineExceeded")) == "OOMKilled"


def test_last_terminated_reason_comes_second():
    pod = pod_with(container(last="Error", waiting="CrashLoopBackOff"))
    assert pod_reason(pod, job_with("BackoffLimitExceeded")) == "Error"


def test_waiting_reason_comes_third():
    pod = pod_with(container(waiting="ImagePullBackOff"))
    assert pod_reason(pod, job_with("DeadlineExceeded")) == "ImagePullBackOff"


def test_job_condition_reason_comes_fourth():
    assert pod_reason(pod_with(container()), job_with("DeadlineExceeded")) == "DeadlineExceeded"
    assert pod_reason(None, job_with("BackoffLimitExceeded")) == "BackoffLimitExceeded"


def test_no_source_gives_none():
    assert pod_reason(pod_with(container()), NO_JOB_REASON) is None
    assert pod_reason(None, NO_JOB_REASON) is None
    assert pod_reason(pod_with(), NO_JOB_REASON) is None


def test_a_higher_source_on_a_later_container_beats_a_lower_source_on_an_earlier_one():
    pod = pod_with(container(waiting="ImagePullBackOff"), container(terminated="OOMKilled"))
    assert pod_reason(pod, NO_JOB_REASON) == "OOMKilled"


def test_an_empty_reason_string_is_skipped():
    pod = pod_with(container(waiting="ImagePullBackOff"))
    pod.status.container_statuses[0].state.terminated = client.V1ContainerStateTerminated(
        exit_code=0, reason=""
    )
    assert pod_reason(pod, NO_JOB_REASON) == "ImagePullBackOff"


@pytest.mark.parametrize(
    ("type", "status"), [("Complete", "True"), ("Failed", "False"), ("Suspended", "True")]
)
def test_only_a_true_failed_condition_counts_as_the_job_reason(type, status):
    assert job_reason(job_with("SomeReason", type=type, status=status)) is None


def test_job_without_status_has_no_reason():
    assert job_reason(client.V1Job(metadata=client.V1ObjectMeta(name="j"))) is None
