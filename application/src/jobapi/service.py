"""Job operations with the idempotency rules (D5)."""

import logging

from jobapi.metrics import Metrics
from jobcore.client import K8sJobs
from jobcore.config import JobDefaults
from jobcore.constants import ANN_REQUEST_HASH
from jobcore.errors import (
    AlreadyExists,
    Conflict,
    InvalidRequest,
    JobError,
    NotFound,
    QuotaExceeded,
    Unavailable,
)
from jobcore.models import JobInfo
from jobcore.spec import MAX_NAME_LENGTH, NAME_RE, build_job, request_hash
from jobcore.status import to_info

log = logging.getLogger(__name__)


class JobService:
    def __init__(self, k8s: K8sJobs, defaults: JobDefaults, metrics: Metrics) -> None:
        self._k8s = k8s
        self._defaults = defaults
        self._metrics = metrics

    def create(self, name: str, command: str, owner: str | None = None) -> tuple[JobInfo, bool]:
        """Return (job, created). created is False for a retry of the same request.

        The owner is recorded on the Job. It is not part of the idempotency key: a retry of
        the same request by another user returns the existing Job.
        """
        try:
            job = build_job(name, command, self._defaults, owner)
        except InvalidRequest:
            self._metrics.submission_rejected.labels("invalid").inc()
            raise
        try:
            return self._create_or_get(job, name, command)
        except Conflict:
            self._metrics.submission_rejected.labels("conflict").inc()
            raise
        except QuotaExceeded:
            # A limit set by the operator, not a platform fault. No alert.
            self._metrics.submission_rejected.labels("quota").inc()
            raise
        except Unavailable:
            self._metrics.submission_errors.labels("k8s_unavailable").inc()
            raise
        except JobError:
            self._metrics.submission_errors.labels("internal").inc()
            raise

    def _create_or_get(self, job, name: str, command: str) -> tuple[JobInfo, bool]:
        wanted = request_hash(command)
        for _ in range(2):
            try:
                created = self._k8s.create_job(job)
            except AlreadyExists:
                try:
                    existing = self._k8s.get_job(name)
                except NotFound:
                    continue  # The Job vanished between create and read. Create again.
                if existing.metadata.deletion_timestamp:
                    # Foreground delete in progress. Returning this Job would hand out one that
                    # is about to disappear. The name is free again once it is gone.
                    raise Conflict(f"job {name} is being deleted, retry later") from None
                if (existing.metadata.annotations or {}).get(ANN_REQUEST_HASH) == wanted:
                    return to_info(existing), False
                raise Conflict(f"job {name} already exists with a different command") from None
            self._metrics.jobs_submitted.inc()
            return to_info(created), True
        raise Conflict(f"name {name} is in use by a job this API does not manage")

    def get(self, name: str) -> JobInfo:
        if len(name) > MAX_NAME_LENGTH or not NAME_RE.match(name):
            raise NotFound(f"job {name} not found")
        return to_info(self._k8s.get_job(name))

    def list(self) -> list[JobInfo]:
        infos = [to_info(job) for job in self._k8s.list_jobs()]
        return sorted(
            infos, key=lambda i: i.created_at.timestamp() if i.created_at else 0, reverse=True
        )

    def delete(self, name: str) -> None:
        if len(name) > MAX_NAME_LENGTH or not NAME_RE.match(name):
            raise NotFound(f"job {name} not found")
        self._k8s.delete_job(name)
