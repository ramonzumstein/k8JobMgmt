"""Collect `kjob inspect` data from the Job, its Pods and their events."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from jobcore.client import K8sJobs
from jobcore.errors import JobError, Unavailable
from jobcore.models import JobInfo, iso
from jobcore.status import to_info

EVENT_LIMIT = 5
_EPOCH = datetime.min.replace(tzinfo=UTC)


def _statuses(pod) -> list:
    return list(pod.status.container_statuses or []) if pod and pod.status else []


def _terminated(status):
    return status.state.terminated if status.state else None


def _last_terminated(status):
    return status.last_state.terminated if status.last_state else None


def _waiting(status):
    return status.state.waiting if status.state else None


def job_reason(job) -> str | None:
    """Reason of the Job's Failed condition. Example: DeadlineExceeded."""
    for cond in (job.status.conditions or []) if job.status else []:
        if cond.type == "Failed" and cond.status == "True" and cond.reason:
            return cond.reason
    return None


def pod_reason(pod, job) -> str | None:
    """First found: terminated reason, last terminated reason, waiting reason, Job condition."""
    statuses = _statuses(pod)
    for pick in (_terminated, _last_terminated, _waiting):
        for status in statuses:
            found = pick(status)
            if found is not None and found.reason:
                return found.reason
    return job_reason(job)


@dataclass(frozen=True)
class EventInfo:
    type: str
    reason: str
    message: str
    count: int
    time: datetime | None

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "reason": self.reason,
            "message": self.message,
            "count": self.count,
            "time": iso(self.time),
        }


@dataclass(frozen=True)
class InspectData:
    info: JobInfo
    pod: str | None
    node: str | None
    restarts: int
    reason: str | None
    attempts: int
    exit_code: int | None
    message: str | None
    events: list[EventInfo]

    def to_dict(self) -> dict:
        return {
            **self.info.to_dict(),
            "pod": self.pod,
            "node": self.node,
            "restarts": self.restarts,
            "reason": self.reason,
            "attempts": self.attempts,
            "exitCode": self.exit_code,
            "message": self.message,
            "events": [event.to_dict() for event in self.events],
        }


def _terminated_state(pod):
    statuses = _statuses(pod)
    for pick in (_terminated, _last_terminated):
        for status in statuses:
            found = pick(status)
            if found is not None:
                return found
    return None


def _event_time(event) -> datetime | None:
    return (
        event.last_timestamp
        or event.event_time
        or event.first_timestamp
        or (event.metadata.creation_timestamp if event.metadata else None)
    )


def _recent_events(raw: list, limit: int) -> list[EventInfo]:
    ordered = sorted(raw, key=lambda e: _event_time(e) or _EPOCH)[-limit:]
    return [
        EventInfo(
            type=e.type or "",
            reason=e.reason or "",
            message=e.message or "",
            count=e.count or 1,
            time=_event_time(e),
        )
        for e in ordered
    ]


def collect(
    k8s: K8sJobs, name: str, warn: Callable[[str], None] = lambda message: None
) -> InspectData:
    """Raise NotFound for an unknown Job. Event errors only warn, except an outage."""
    k8s.get_job(name)  # Raises NotFound early, before the pod and event calls.
    pods = sorted(
        k8s.list_pods(name),
        key=lambda p: (p.metadata.creation_timestamp or _EPOCH, p.metadata.name),
    )
    # Read the Job after the pods. The Job controller updates the Job after the pod
    # ends, so a Job read first can still say Running next to a pod that has exited.
    job = k8s.get_job(name)
    newest = pods[-1] if pods else None
    restarts = sum(s.restart_count or 0 for pod in pods for s in _statuses(pod))
    ended = _terminated_state(newest)
    try:
        raw_events = k8s.list_events(newest.metadata.name if newest else name)
    except Unavailable:
        raise
    except JobError as exc:
        warn(f"could not read events: {exc}")
        raw_events = []
    return InspectData(
        info=to_info(job),
        pod=newest.metadata.name if newest else None,
        node=newest.spec.node_name if newest and newest.spec else None,
        restarts=restarts,
        reason=pod_reason(newest, job),
        attempts=len(pods),
        exit_code=ended.exit_code if ended else None,
        message=ended.message if ended else None,
        events=_recent_events(raw_events, EVENT_LIMIT),
    )
