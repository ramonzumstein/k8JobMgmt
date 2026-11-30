"""In-memory fakes of the Kubernetes batch and core APIs. API and CLI tests use them.

The fakes model what the code needs: unique names, resourceVersion conflicts on patch,
label selectors, watch events, pods, events, and API outages.
"""

import copy
import threading
import uuid
from datetime import UTC, datetime

from kubernetes import client
from kubernetes.client.exceptions import ApiException

from jobcore.client import K8sJobs


def _matches(labels: dict | None, selector: str | None) -> bool:
    if not selector:
        return True
    labels = labels or {}
    for term in selector.split(","):
        key, _, value = term.partition("=")
        if labels.get(key) != value:
            return False
    return True


def _atomic(method):
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    wrapper.__name__ = method.__name__
    return wrapper


class FakeBatchApi:
    def __init__(self) -> None:
        self.jobs: dict[str, client.V1Job] = {}
        self.events: list[tuple[int, str, client.V1Job]] = []
        self.fail: Exception | None = None  # Every call raises this while it is set.
        self.calls: list[str] = []
        self._rv = 0
        # The real API server runs writes one at a time. The lock does the same here.
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ plumbing
    def _bump(self) -> str:
        self._rv += 1
        return str(self._rv)

    def _enter(self, call: str) -> None:
        self.calls.append(call)
        if self.fail is not None:
            raise self.fail

    def _emit(self, kind: str, job: client.V1Job) -> None:
        self.events.append((self._rv, kind, copy.deepcopy(job)))

    def _get(self, name: str) -> client.V1Job:
        if name not in self.jobs:
            raise ApiException(status=404, reason="NotFound")
        return self.jobs[name]

    # ------------------------------------------------------------------ API surface
    @_atomic
    def create_namespaced_job(self, namespace, body, **_):
        self._enter("create")
        name = body.metadata.name
        if name in self.jobs:
            raise ApiException(status=409, reason="AlreadyExists")
        job = copy.deepcopy(body)
        job.metadata.uid = str(uuid.uuid4())
        job.metadata.namespace = namespace
        job.metadata.creation_timestamp = datetime.now(UTC)
        job.metadata.resource_version = self._bump()
        job.status = client.V1JobStatus()
        self.jobs[name] = job
        self._emit("ADDED", job)
        return copy.deepcopy(job)

    def read_namespaced_job(self, name, namespace, **_):
        self._enter("read")
        return copy.deepcopy(self._get(name))

    def list_namespaced_job(self, namespace, label_selector=None, **_):
        self._enter("list")
        items = [
            copy.deepcopy(job)
            for job in self.jobs.values()
            if _matches(job.metadata.labels, label_selector)
        ]
        return client.V1JobList(
            items=items, metadata=client.V1ListMeta(resource_version=str(self._rv))
        )

    @_atomic
    def patch_namespaced_job(self, name, namespace, body, **_):
        self._enter("patch")
        job = self._get(name)
        meta = body.get("metadata", {})
        wanted = meta.get("resourceVersion")
        if wanted is not None and wanted != job.metadata.resource_version:
            raise ApiException(status=409, reason="Conflict")
        annotations = dict(job.metadata.annotations or {})
        for key, value in (meta.get("annotations") or {}).items():
            if value is None:
                annotations.pop(key, None)
            else:
                annotations[key] = value
        job.metadata.annotations = annotations
        job.metadata.resource_version = self._bump()
        self._emit("MODIFIED", job)
        return copy.deepcopy(job)

    @_atomic
    def delete_namespaced_job(self, name, namespace, **_):
        self._enter("delete")
        job = self._get(name)
        del self.jobs[name]
        self._bump()
        self._emit("DELETED", job)
        return client.V1Status(status="Success")

    # ------------------------------------------------------------------ test helpers
    def set_running(self, name: str) -> None:
        job = self._get(name)
        job.status = client.V1JobStatus(active=1, ready=1, start_time=datetime.now(UTC))
        job.metadata.resource_version = self._bump()
        self._emit("MODIFIED", job)

    def finish(self, name: str, succeeded: bool = True) -> None:
        job = self._get(name)
        now = datetime.now(UTC)
        kind = "Complete" if succeeded else "Failed"
        job.status = client.V1JobStatus(
            active=0,
            start_time=job.status.start_time or now,
            completion_time=now if succeeded else None,
            succeeded=1 if succeeded else 0,
            failed=0 if succeeded else 1,
            conditions=[client.V1JobCondition(type=kind, status="True", last_transition_time=now)],
        )
        job.metadata.resource_version = self._bump()
        self._emit("MODIFIED", job)


class FakeCoreApi:
    def __init__(self) -> None:
        self.pods: list[client.V1Pod] = []
        self.events: list[client.CoreV1Event] = []
        self.logs: dict[str, str] = {}  # Pod name to log text.
        self.fail: Exception | None = None  # Every call raises this while it is set.
        self._phase_script: list[tuple[str, str]] = []
        self.token_requests: list[tuple[str, str, list[str]]] = []
        self.auth: FakeAuthApi | None = None

    def _enter(self) -> None:
        if self.fail is not None:
            raise self.fail

    def _pod(self, name: str) -> client.V1Pod:
        for pod in self.pods:
            if pod.metadata.name == name:
                return pod
        raise ApiException(status=404, reason="NotFound")

    def list_namespaced_pod(self, namespace, label_selector=None, **_):
        self._enter()
        items = [p for p in self.pods if _matches(p.metadata.labels, label_selector)]
        return client.V1PodList(items=copy.deepcopy(items))

    def create_namespaced_service_account_token(self, name, namespace, body, **_):
        """TokenRequest. Returns a token the FakeAuthApi of the same fake cluster accepts."""
        self._enter()
        self.token_requests.append((name, namespace, list(body.spec.audiences or [])))
        token = f"token-{namespace}-{name}-{len(self.token_requests)}"
        if self.auth is not None:
            self.auth.add_token(
                token,
                f"system:serviceaccount:{namespace}:{name}",
                ["system:serviceaccounts", f"system:serviceaccounts:{namespace}"],
                audiences=list(body.spec.audiences or []),
            )
        expiry = datetime.now(UTC)
        return client.AuthenticationV1TokenRequest(
            spec=body.spec,
            status=client.V1TokenRequestStatus(token=token, expiration_timestamp=expiry),
        )

    def read_namespaced_pod_log(self, name, namespace, **_):
        self._enter()
        pod = self._pod(name)
        if pod.status.phase == "Pending":  # The real API answers 400 while the container waits.
            raise ApiException(status=400, reason="Bad Request")
        return self.logs.get(name, "")

    def schedule_phase(self, pod_name: str, phase: str) -> None:
        """Set the pod phase during the next pod watch. Models a pod that starts later."""
        self._phase_script.append((pod_name, phase))

    def watch_pods(self, label_selector=None):
        self._enter()
        for pod in [p for p in self.pods if _matches(p.metadata.labels, label_selector)]:
            yield {"type": "ADDED", "object": copy.deepcopy(pod)}
        queued, self._phase_script = self._phase_script, []
        for name, phase in queued:
            pod = self._pod(name)
            pod.status.phase = phase
            yield {"type": "MODIFIED", "object": copy.deepcopy(pod)}

    def list_namespaced_event(self, namespace, field_selector=None, **_):
        self._enter()
        name = (field_selector or "").partition("=")[2]
        items = [e for e in self.events if not name or e.involved_object.name == name]
        return client.CoreV1EventList(items=copy.deepcopy(items))

    def add_pod(
        self,
        job_name: str,
        pod_name: str,
        node: str = "worker-1",
        phase: str = "Running",
        restarts: int = 0,
        terminated_reason: str | None = None,
        exit_code: int | None = None,
        message: str | None = None,
    ) -> client.V1Pod:
        state = client.V1ContainerState()
        if terminated_reason is not None:
            state = client.V1ContainerState(
                terminated=client.V1ContainerStateTerminated(
                    reason=terminated_reason, exit_code=exit_code or 0, message=message
                )
            )
        pod = client.V1Pod(
            metadata=client.V1ObjectMeta(
                name=pod_name, labels={"job-name": job_name}, creation_timestamp=datetime.now(UTC)
            ),
            spec=client.V1PodSpec(node_name=node, containers=[client.V1Container(name="job")]),
            status=client.V1PodStatus(
                phase=phase,
                container_statuses=[
                    client.V1ContainerStatus(
                        name="job",
                        image="busybox",
                        image_id="",
                        ready=False,
                        restart_count=restarts,
                        state=state,
                    )
                ],
            ),
        )
        self.pods.append(pod)
        return pod


TEST_TOKEN = "test-token"
TEST_USER = "system:serviceaccount:jobplatform-users:tester"
TEST_GROUPS = ["system:serviceaccounts", "system:serviceaccounts:jobplatform-users"]


class FakeAuthApi:
    """TokenReview and SubjectAccessReview.

    `tokens`: token to (user, groups, audiences). `grants`: (user or group, verb) pairs that
    RBAC allows. The default token is allowed every verb through its group.
    """

    def __init__(self) -> None:
        self.tokens: dict[str, tuple[str, list[str], list[str]]] = {}
        self.grants: set[tuple[str, str]] = set()
        self.reviews: list[str] = []
        self.fail: Exception | None = None
        self.add_token(TEST_TOKEN, TEST_USER, TEST_GROUPS)
        for verb in ("create", "delete", "get", "list"):
            self.grants.add(("system:serviceaccounts:jobplatform-users", verb))

    def add_token(self, token, user, groups, audiences=("job-api",)) -> None:
        self.tokens[token] = (user, list(groups), list(audiences))

    def create_token_review(self, body, **_):
        self.reviews.append("token")
        if self.fail is not None:
            raise self.fail
        entry = self.tokens.get(body.spec.token)
        wanted = list(body.spec.audiences or [])
        if entry is None or not set(wanted) <= set(entry[2]):
            return client.V1TokenReview(
                spec=body.spec, status=client.V1TokenReviewStatus(authenticated=False)
            )
        user, groups, audiences = entry
        return client.V1TokenReview(
            spec=body.spec,
            status=client.V1TokenReviewStatus(
                authenticated=True,
                audiences=wanted,
                user=client.V1UserInfo(username=user, groups=groups),
            ),
        )

    def create_subject_access_review(self, body, **_):
        self.reviews.append("access")
        if self.fail is not None:
            raise self.fail
        spec = body.spec
        verb = spec.resource_attributes.verb
        subjects = [spec.user, *(spec.groups or [])]
        allowed = any((s, verb) in self.grants for s in subjects)
        return client.V1SubjectAccessReview(
            spec=spec, status=client.V1SubjectAccessReviewStatus(allowed=allowed)
        )


class FakeWatch:
    """Replay recorded events, then stop (like a watch timeout).

    Jobs: events after the given resourceVersion. Pods: current pods as ADDED, then phase
    changes queued with FakeCoreApi.schedule_phase. Pod logs: the lines of the log.
    """

    def __init__(self, batch: FakeBatchApi, core: FakeCoreApi | None = None) -> None:
        self._batch = batch
        self._core = core

    def stream(self, func, *args, resource_version=None, **kwargs):
        kind = getattr(func, "__name__", "")
        if kind == "list_namespaced_pod":
            yield from self._core.watch_pods(kwargs.get("label_selector"))
            return
        if kind == "read_namespaced_pod_log":
            yield from self._core.read_namespaced_pod_log(args[0], args[1]).splitlines()
            return
        self._batch._enter("watch")
        start = int(resource_version or 0)
        for rv, kind, job in list(self._batch.events):
            if rv > start:
                yield {"type": kind, "object": copy.deepcopy(job)}


def fake_k8s(namespace: str = "jobs") -> tuple[K8sJobs, FakeBatchApi, FakeCoreApi]:
    """Fake cluster. The auth fake is `k8s._authn` (the same object serves both reviews)."""
    batch, core, auth = FakeBatchApi(), FakeCoreApi(), FakeAuthApi()
    core.auth = auth

    def watch_factory():
        return FakeWatch(batch, core)

    k8s = K8sJobs(batch, core, namespace, watch_factory=watch_factory, authn=auth, authz=auth)
    return k8s, batch, core
