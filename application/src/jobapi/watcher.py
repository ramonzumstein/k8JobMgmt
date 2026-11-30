"""Completion watcher (D4).

Every replica runs one. A replica claims a finished Job with a guarded annotation patch.
Only one replica wins. It uploads the artifact and counts the Job.
If the winner crashes, the claim goes stale. Another replica takes over.
The artifact key is the same for every try. A second upload does no harm.
"""

import logging
import threading
import time
from collections.abc import Callable

from jobapi.metrics import Metrics
from jobapi.s3 import ArtifactStore, UploadError
from jobcore.client import K8sJobs
from jobcore.constants import (
    ANN_CLAIMED_AT,
    ANN_CLAIMED_BY,
    ANN_UPLOADED,
    STATUS_COMPLETED,
)
from jobcore.errors import JobError, NotFound, Unavailable, VersionConflict
from jobcore.status import is_finished, to_info

log = logging.getLogger(__name__)

# Upload retry per Job: 1 s, then doubled, at most 60 s.
UPLOAD_BACKOFF_START = 1.0
UPLOAD_BACKOFF_MAX = 60.0

ARTIFACT_FIELDS = ("name", "uid", "status", "command", "startTime", "completionTime")


class CompletionWatcher:
    def __init__(
        self,
        k8s: K8sJobs,
        store: ArtifactStore,
        metrics: Metrics,
        pod_name: str,
        claim_timeout: float = 120.0,
        resync_seconds: int = 30,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._k8s = k8s
        self._store = store
        self._metrics = metrics
        self._me = pod_name
        self._claim_timeout = claim_timeout
        self._resync = resync_seconds
        self._clock = clock
        # Set by run(). After stop, no new claims. A dying pod must not hold Jobs.
        self.stop = threading.Event()
        # Failed uploads per Job uid: (next try, last delay). Own claim patches make
        # watch events. Without this map each event starts a new try at once.
        self.monotonic = time.monotonic
        self._retry: dict[str, tuple[float, float]] = {}

    # ------------------------------------------------------------------ one Job
    def _claimable(self, annotations: dict) -> bool:
        owner = annotations.get(ANN_CLAIMED_BY)
        if not owner or owner == self._me:
            return True
        try:
            claimed_at = float(annotations.get(ANN_CLAIMED_AT, "0"))
        except ValueError:
            return True
        return self._clock() - claimed_at > self._claim_timeout

    def process(self, job) -> bool:
        """Handle one Job. Return True if this replica finalized it."""
        if not is_finished(job):
            return False
        annotations = job.metadata.annotations or {}
        if annotations.get(ANN_UPLOADED) == "true" or not self._claimable(annotations):
            return False
        if self.stop.is_set():
            return False
        uid = job.metadata.uid or job.metadata.name
        due = self._retry.get(uid)
        if due and self.monotonic() < due[0]:
            return False
        name = job.metadata.name
        try:
            claimed = self._k8s.patch_annotations(
                name,
                {ANN_CLAIMED_BY: self._me, ANN_CLAIMED_AT: str(self._clock())},
                job.metadata.resource_version,
            )
        except VersionConflict:
            return False  # The Job changed, or another replica claimed it first.
        except NotFound:
            return False  # The TTL controller or a user removed the Job.

        info = to_info(claimed)
        payload = {key: value for key, value in info.to_dict().items() if key in ARTIFACT_FIELDS}
        try:
            self._store.put_result(info.name, info.uid, payload)
        except UploadError as exc:
            self._metrics.s3_upload_errors.inc()
            delay = UPLOAD_BACKOFF_START if due is None else min(due[1] * 2, UPLOAD_BACKOFF_MAX)
            self._retry[uid] = (self.monotonic() + delay, delay)
            log.warning(
                "artifact upload failed, will retry",
                extra={"fields": {"job": name, "error": str(exc), "retry_in_s": delay}},
            )
            return False
        self._retry.pop(uid, None)
        return self._finalize(name, info.status)

    def _finalize(self, name: str, status: str) -> bool:
        """Mark the Job as uploaded. Only the replica whose patch works counts it."""
        for _ in range(3):
            try:
                current = self._k8s.get_job(name)
            except NotFound:
                return False
            if (current.metadata.annotations or {}).get(ANN_UPLOADED) == "true":
                return False
            try:
                self._k8s.patch_annotations(
                    name, {ANN_UPLOADED: "true"}, current.metadata.resource_version
                )
            except VersionConflict:
                continue
            except NotFound:
                return False
            counter = (
                self._metrics.jobs_completed
                if status == STATUS_COMPLETED
                else self._metrics.jobs_failed
            )
            counter.inc()
            log.info("artifact stored", extra={"fields": {"job": name, "status": status}})
            return True
        return False

    # ------------------------------------------------------------------ loops
    def sync_once(self) -> str | None:
        """List all Jobs. Process the finished ones. Return the resourceVersion of the list."""
        jobs, version = self._k8s.list_jobs_with_version()
        # Forget retry state of Jobs that are gone. The map stays bounded.
        present = {job.metadata.uid or job.metadata.name for job in jobs}
        for uid in list(self._retry):
            if uid not in present:
                del self._retry[uid]
        for job in jobs:
            self.process(job)
        return version

    def pending_retries(self) -> int:
        return len(self._retry)

    def run_cycle(self) -> None:
        """One list, then one watch of at most resync_seconds."""
        version = self.sync_once()
        for kind, job in self._k8s.watch_jobs(version, timeout_seconds=self._resync):
            if self.stop.is_set():
                return
            if kind in ("ADDED", "MODIFIED"):
                self.process(job)

    def release_claims(self) -> int:
        """Drop own claims that are not finalized. Return how many.

        Another replica can then take the Job at once, without the claim timeout.
        """
        try:
            jobs, _ = self._k8s.list_jobs_with_version()
        except JobError:
            return 0
        released = 0
        for job in jobs:
            annotations = job.metadata.annotations or {}
            if (
                annotations.get(ANN_CLAIMED_BY) != self._me
                or annotations.get(ANN_UPLOADED) == "true"
            ):
                continue
            try:
                # Guarded patch. Skip the Job if it changed since the list.
                self._k8s.patch_annotations(
                    job.metadata.name,
                    {ANN_CLAIMED_BY: None, ANN_CLAIMED_AT: None},
                    job.metadata.resource_version,
                )
                released += 1
            except JobError:
                continue
        if released:
            log.info("released claims", extra={"fields": {"count": released}})
        return released

    def run(self, stop: threading.Event) -> None:
        self.stop = stop
        backoff = 1.0
        while not stop.is_set():
            started = time.monotonic()
            try:
                self.run_cycle()
                backoff = 1.0
                if time.monotonic() - started < 1.0:
                    stop.wait(
                        1.0
                    )  # The watch ended at once (for example, it expired). Wait. Do not spin.
            except Unavailable as exc:
                log.warning(
                    "kubernetes API unavailable, retrying",
                    extra={"fields": {"error": str(exc), "backoff": backoff}},
                )
                stop.wait(backoff)
                backoff = min(backoff * 2, 30.0)
            except Exception:
                log.exception("watcher cycle failed, retrying")
                stop.wait(backoff)
                backoff = min(backoff * 2, 30.0)
        self.release_claims()
