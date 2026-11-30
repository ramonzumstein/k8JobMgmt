"""The only code that calls the Kubernetes client. It maps client errors to domain errors."""

import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from typing import Any

import urllib3
from kubernetes import client, config, watch
from kubernetes.client.exceptions import ApiException

from jobcore.constants import (
    LABEL_MANAGED_BY,
    MANAGED_BY_VALUE,
    MANAGED_SELECTOR,
    POD_LABEL_JOB_NAME,
)
from jobcore.errors import (
    AlreadyExists,
    JobError,
    NotFound,
    QuotaExceeded,
    Unavailable,
    VersionConflict,
)

log = logging.getLogger(__name__)

_UNAVAILABLE_STATUSES = {429, 500, 502, 503, 504}
_EPOCH = datetime.min.replace(tzinfo=UTC)
# A log stream can stay quiet for long. Its read timeout is longer than for normal calls.
_LOG_STREAM_TIMEOUT = 3600.0
_POD_WATCH_SECONDS = 30


def _has_started(pod: client.V1Pod) -> bool:
    return pod.status is not None and pod.status.phase not in (None, "Pending")


def _pod_key(pod: client.V1Pod) -> tuple[datetime, str]:
    """Sort key. The newest pod sorts last."""
    return (pod.metadata.creation_timestamp or _EPOCH, pod.metadata.name)


class K8sJobs:
    def __init__(
        self,
        batch: Any,
        core: Any,
        namespace: str,
        watch_factory: Callable[[], Any] = watch.Watch,
        request_timeout: tuple[float, float] = (3.0, 10.0),
        authn: Any = None,
        authz: Any = None,
    ) -> None:
        self._batch = batch
        self._core = core
        # AuthenticationV1Api and AuthorizationV1Api. Only the API uses them (D23).
        self._authn = authn
        self._authz = authz
        self.namespace = namespace
        self._watch_factory = watch_factory
        self._timeout = request_timeout
        # Set after every call. The k8s_api_reachable gauge reads it.
        self.reachable = True

    @classmethod
    def from_environment(cls, namespace: str, context: str | None = None) -> "K8sJobs":
        """Use in-cluster config inside a pod. Else use the local kubeconfig."""
        if context is None and os.environ.get("KUBERNETES_SERVICE_HOST"):
            config.load_incluster_config()
        else:
            config.load_kube_config(context=context)
        return cls(
            client.BatchV1Api(),
            client.CoreV1Api(),
            namespace,
            authn=client.AuthenticationV1Api(),
            authz=client.AuthorizationV1Api(),
        )

    # ------------------------------------------------------------------ helpers
    def _call(self, fn: Callable, *args, on_conflict: type[JobError] = VersionConflict, **kwargs):
        try:
            result = fn(*args, _request_timeout=self._timeout, **kwargs)
        except ApiException as exc:
            if exc.status in _UNAVAILABLE_STATUSES:
                self.reachable = False
                raise Unavailable(f"kubernetes API error {exc.status}: {exc.reason}") from exc
            self.reachable = True
            if exc.status == 404:
                raise NotFound(exc.reason or "not found") from exc
            if exc.status == 409:
                raise on_conflict(exc.reason or "conflict") from exc
            # Quota rejections are 403 too. Only the body tells them apart.
            if exc.status == 403 and "exceeded quota" in (exc.body or ""):
                raise QuotaExceeded("namespace quota for jobs is exhausted") from exc
            raise JobError(f"kubernetes API error {exc.status}: {exc.reason}") from exc
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            self.reachable = False
            raise Unavailable(f"kubernetes API unreachable: {exc}") from exc
        self.reachable = True
        return result

    @staticmethod
    def _is_managed(job: client.V1Job) -> bool:
        labels = job.metadata.labels or {}
        return labels.get(LABEL_MANAGED_BY) == MANAGED_BY_VALUE

    # ------------------------------------------------------------------ jobs
    def create_job(self, job: client.V1Job) -> client.V1Job:
        return self._call(
            self._batch.create_namespaced_job, self.namespace, job, on_conflict=AlreadyExists
        )

    def get_job(self, name: str) -> client.V1Job:
        job = self._call(self._batch.read_namespaced_job, name, self.namespace)
        if not self._is_managed(job):
            raise NotFound(f"job {name} is not managed by the platform")
        return job

    def list_jobs_with_version(self) -> tuple[list[client.V1Job], str | None]:
        result = self._call(
            self._batch.list_namespaced_job, self.namespace, label_selector=MANAGED_SELECTOR
        )
        return list(result.items or []), (
            result.metadata.resource_version if result.metadata else None
        )

    def list_jobs(self) -> list[client.V1Job]:
        return self.list_jobs_with_version()[0]

    def delete_job(self, name: str) -> None:
        self.get_job(name)  # Do not delete Jobs the platform does not manage.
        self._call(
            self._batch.delete_namespaced_job,
            name,
            self.namespace,
            propagation_policy="Foreground",
        )

    def patch_annotations(
        self, name: str, annotations: dict[str, str | None], resource_version: str | None = None
    ) -> client.V1Job:
        """Merge annotations. If resource_version is set, the patch fails when the Job changed."""
        metadata: dict[str, Any] = {"annotations": annotations}
        if resource_version:
            metadata["resourceVersion"] = resource_version
        return self._call(
            self._batch.patch_namespaced_job,
            name,
            self.namespace,
            {"metadata": metadata},
            _content_type="application/merge-patch+json",
        )

    def watch_jobs(
        self, resource_version: str | None, timeout_seconds: int = 60
    ) -> Iterator[tuple[str, client.V1Job]]:
        """Yield (event_type, job). Stop at the watch timeout or when the version is too old."""
        stream = self._watch_factory()
        try:
            for event in stream.stream(
                self._batch.list_namespaced_job,
                self.namespace,
                label_selector=MANAGED_SELECTOR,
                resource_version=resource_version,
                timeout_seconds=timeout_seconds,
                _request_timeout=(self._timeout[0], timeout_seconds + 10),
            ):
                self.reachable = True
                yield event["type"], event["object"]
        except ApiException as exc:
            if exc.status == 410:  # Version too old. The caller lists again.
                return
            if exc.status in _UNAVAILABLE_STATUSES:
                self.reachable = False
                raise Unavailable(f"kubernetes API error {exc.status}: {exc.reason}") from exc
            raise JobError(f"kubernetes API error {exc.status}: {exc.reason}") from exc
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            self.reachable = False
            raise Unavailable(f"kubernetes API unreachable: {exc}") from exc

    # ------------------------------------------------------------------ authentication
    def review_token(self, token: str, audience: str) -> tuple[str, list[str]] | None:
        """TokenReview. Return (user name, groups), or None if the cluster rejects the token.

        The audience must be in the token. A token for the Kubernetes API itself does not work.
        """
        body = client.V1TokenReview(
            spec=client.V1TokenReviewSpec(token=token, audiences=[audience])
        )
        status = self._call(self._authn.create_token_review, body).status
        if not status or not status.authenticated or not status.user:
            return None
        if status.audiences is not None and audience not in status.audiences:
            return None
        return status.user.username, list(status.user.groups or [])

    def review_access(
        self, user: str, groups: list[str], verb: str, group: str, resource: str
    ) -> bool:
        """SubjectAccessReview in this namespace. True if RBAC allows the verb."""
        body = client.V1SubjectAccessReview(
            spec=client.V1SubjectAccessReviewSpec(
                user=user,
                groups=groups,
                resource_attributes=client.V1ResourceAttributes(
                    namespace=self.namespace, verb=verb, group=group, resource=resource
                ),
            )
        )
        status = self._call(self._authz.create_subject_access_review, body).status
        return bool(status and status.allowed)

    def create_token(
        self, service_account: str, namespace: str, audience: str, seconds: int
    ) -> tuple[str, datetime | None]:
        """TokenRequest for a ServiceAccount. Used by `kjob login`. Return (token, expiry)."""
        body = client.AuthenticationV1TokenRequest(
            spec=client.V1TokenRequestSpec(audiences=[audience], expiration_seconds=seconds)
        )
        result = self._call(
            self._core.create_namespaced_service_account_token, service_account, namespace, body
        )
        return result.status.token, result.status.expiration_timestamp

    # ------------------------------------------------------------------ pods and events
    def list_pods(self, job_name: str) -> list[client.V1Pod]:
        result = self._call(
            self._core.list_namespaced_pod,
            self.namespace,
            label_selector=f"{POD_LABEL_JOB_NAME}={job_name}",
        )
        return list(result.items or [])

    def list_events(self, involved_name: str) -> list[client.CoreV1Event]:
        result = self._call(
            self._core.list_namespaced_event,
            self.namespace,
            field_selector=f"involvedObject.name={involved_name}",
        )
        return list(result.items or [])

    # ------------------------------------------------------------------ pod logs
    @contextmanager
    def _translated_errors(self):
        """Map client errors raised in the block to domain errors. Used for streaming calls."""
        try:
            yield
        except ApiException as exc:
            if exc.status in _UNAVAILABLE_STATUSES:
                self.reachable = False
                raise Unavailable(f"kubernetes API error {exc.status}: {exc.reason}") from exc
            if exc.status == 404:
                raise NotFound(exc.reason or "not found") from exc
            raise JobError(f"kubernetes API error {exc.status}: {exc.reason}") from exc
        except (urllib3.exceptions.HTTPError, OSError) as exc:
            self.reachable = False
            raise Unavailable(f"kubernetes API unreachable: {exc}") from exc

    def _newest_pod(self, job_name: str) -> client.V1Pod | None:
        pods = self.list_pods(job_name)
        return max(pods, key=_pod_key) if pods else None

    def _wait_for_pod_start(self, job_name: str, start_timeout: float) -> client.V1Pod:
        """Return the newest pod of the Job after it leaves Pending."""
        deadline = time.monotonic() + start_timeout
        while True:
            pod = self._newest_pod(job_name)
            if pod is not None and _has_started(pod):
                return pod
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise JobError(f"no pod of job {job_name} started within {start_timeout:g} seconds")
            floor = _pod_key(pod) if pod is not None else (_EPOCH, "")
            self._watch_for_start(job_name, floor, min(int(remaining) + 1, _POD_WATCH_SECONDS))

    def _watch_for_start(self, job_name: str, floor: tuple[datetime, str], seconds: int) -> None:
        """Return when a pod at least as new as `floor` has started. Also return at watch timeout.

        The watch replays existing pods first. Pending pods do not end the wait.
        Pods older than `floor` do not end it either. Example: the failed attempt before a retry.
        """
        with self._translated_errors():
            events = self._watch_factory().stream(
                self._core.list_namespaced_pod,
                self.namespace,
                label_selector=f"{POD_LABEL_JOB_NAME}={job_name}",
                timeout_seconds=seconds,
                _request_timeout=(self._timeout[0], seconds + 10),
            )
            with closing(events):
                for event in events:
                    pod = event["object"]
                    if event["type"] != "DELETED" and _has_started(pod) and _pod_key(pod) >= floor:
                        return

    def pod_logs(
        self, job_name: str, follow: bool = False, start_timeout: float = 300.0
    ) -> Iterator[str]:
        """Yield log lines of the newest pod of a Job. Lines have no trailing newline.

        Without `follow`, the pod must have started. With `follow`, wait up to `start_timeout`
        seconds for the pod to leave Pending. Then stream until the container ends.
        This is a generator. Errors appear when you read the lines.
        """
        if follow:
            pod = self._wait_for_pod_start(job_name, start_timeout)
        else:
            pod = self._newest_pod(job_name)
            if pod is None:
                raise NotFound(f"no pods found for job {job_name}")
            if not _has_started(pod):
                raise JobError(f"pod {pod.metadata.name} has not started yet")
        name = pod.metadata.name
        if not follow:
            text = self._call(self._core.read_namespaced_pod_log, name, self.namespace)
            yield from text.splitlines()
            return
        with self._translated_errors():
            lines = self._watch_factory().stream(
                self._core.read_namespaced_pod_log,
                name,
                self.namespace,
                _request_timeout=(self._timeout[0], _LOG_STREAM_TIMEOUT),
            )
            with closing(lines):
                yield from lines
