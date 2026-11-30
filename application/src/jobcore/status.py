"""Map a Kubernetes Job to one of four states."""

from kubernetes import client

from jobcore.constants import (
    ANN_COMMAND,
    ANN_OWNER,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RUNNING,
)
from jobcore.models import JobInfo


def _condition(job: client.V1Job, kind: str):
    for cond in (job.status.conditions or []) if job.status else []:
        if cond.type == kind and cond.status == "True":
            return cond
    return None


def is_finished(job: client.V1Job) -> bool:
    return job_status(job) in (STATUS_COMPLETED, STATUS_FAILED)


def job_status(job: client.V1Job) -> str:
    if _condition(job, "Complete"):
        return STATUS_COMPLETED
    if _condition(job, "Failed"):
        return STATUS_FAILED
    status = job.status
    if status and (status.active or 0) > 0 and (status.ready or 0) > 0:
        return STATUS_RUNNING
    return STATUS_PENDING


def completion_time(job: client.V1Job):
    """Time the Job reached its final state. None if it is still running."""
    if job.status is None:
        return None
    done = _condition(job, "Complete")
    if done:
        return job.status.completion_time or done.last_transition_time
    failed = _condition(job, "Failed")
    if failed:
        return failed.last_transition_time
    return None


def command_of(job: client.V1Job) -> str:
    annotated = (job.metadata.annotations or {}).get(ANN_COMMAND)
    if annotated is not None:
        return annotated
    try:
        return " ".join(job.spec.template.spec.containers[0].command[2:])
    except (AttributeError, IndexError, TypeError):
        return ""


def to_info(job: client.V1Job) -> JobInfo:
    return JobInfo(
        name=job.metadata.name,
        uid=job.metadata.uid or "",
        status=job_status(job),
        command=command_of(job),
        created_at=job.metadata.creation_timestamp,
        start_time=job.status.start_time if job.status else None,
        completion_time=completion_time(job),
        owner=(job.metadata.annotations or {}).get(ANN_OWNER),
    )
