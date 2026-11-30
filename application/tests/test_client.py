import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import urllib3
from kubernetes import client as kube
from kubernetes.client.exceptions import ApiException

from jobcore.client import K8sJobs
from jobcore.errors import AlreadyExists, JobError, NotFound, Unavailable, VersionConflict
from jobcore.spec import build_job


def test_create_then_get_roundtrip(k8s, defaults):
    client, _, _ = k8s
    created = client.create_job(build_job("j1", "sleep 1", defaults))
    assert client.get_job("j1").metadata.uid == created.metadata.uid


def test_duplicate_create_raises_already_exists(k8s, defaults):
    client, _, _ = k8s
    client.create_job(build_job("j1", "sleep 1", defaults))
    with pytest.raises(AlreadyExists):
        client.create_job(build_job("j1", "sleep 1", defaults))


def test_get_unknown_job_raises_not_found(k8s):
    client, _, _ = k8s
    with pytest.raises(NotFound):
        client.get_job("nope")


def test_unmanaged_jobs_are_invisible(k8s, defaults):
    client, batch, _ = k8s
    job = build_job("foreign", "sleep 1", defaults)
    job.metadata.labels = {}
    batch.create_namespaced_job("jobs", job)
    with pytest.raises(NotFound):
        client.get_job("foreign")
    with pytest.raises(NotFound):
        client.delete_job("foreign")
    assert client.list_jobs() == []


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_server_errors_map_to_unavailable(k8s, status):
    client, batch, _ = k8s
    batch.fail = ApiException(status=status, reason="boom")
    with pytest.raises(Unavailable):
        client.list_jobs()
    assert client.reachable is False


def test_connection_errors_map_to_unavailable(k8s):
    client, batch, _ = k8s
    batch.fail = urllib3.exceptions.MaxRetryError(None, "https://k8s", "refused")
    with pytest.raises(Unavailable):
        client.list_jobs()
    batch.fail = ConnectionRefusedError("refused")
    with pytest.raises(Unavailable):
        client.list_jobs()


def test_forbidden_is_an_internal_error_not_unavailable(k8s):
    client, batch, _ = k8s
    batch.fail = ApiException(status=403, reason="Forbidden")
    with pytest.raises(JobError) as info:
        client.list_jobs()
    assert not isinstance(info.value, Unavailable)


def test_reachable_recovers_after_a_successful_call(k8s):
    client, batch, _ = k8s
    batch.fail = ApiException(status=503, reason="down")
    with pytest.raises(Unavailable):
        client.list_jobs()
    batch.fail = None
    client.list_jobs()
    assert client.reachable is True


def test_patch_with_stale_resource_version_conflicts(k8s, defaults):
    client, _, _ = k8s
    created = client.create_job(build_job("j1", "sleep 1", defaults))
    client.patch_annotations("j1", {"a": "1"}, created.metadata.resource_version)
    with pytest.raises(VersionConflict):
        client.patch_annotations("j1", {"a": "2"}, created.metadata.resource_version)


def test_patch_merges_annotations(k8s, defaults):
    client, _, _ = k8s
    client.create_job(build_job("j1", "sleep 1", defaults))
    client.patch_annotations("j1", {"a": "1"})
    client.patch_annotations("j1", {"b": "2"})
    annotations = client.get_job("j1").metadata.annotations
    assert annotations["a"] == "1" and annotations["b"] == "2"


def test_delete_removes_the_job(k8s, defaults):
    client, _, _ = k8s
    client.create_job(build_job("j1", "sleep 1", defaults))
    client.delete_job("j1")
    with pytest.raises(NotFound):
        client.get_job("j1")


def test_list_pods_filters_by_job(k8s, defaults):
    client, _, core = k8s
    core.add_pod("j1", "j1-aaa")
    core.add_pod("j2", "j2-bbb")
    assert [p.metadata.name for p in client.list_pods("j1")] == ["j1-aaa"]


def test_watch_yields_events_after_the_given_version(k8s, defaults):
    client, batch, _ = k8s
    client.create_job(build_job("j1", "sleep 1", defaults))
    _, version = client.list_jobs_with_version()
    batch.finish("j1")
    events = list(client.watch_jobs(version))
    assert [kind for kind, _ in events] == ["MODIFIED"]


def test_watch_returns_quietly_when_the_version_expired(k8s):
    client, batch, _ = k8s
    batch.fail = ApiException(status=410, reason="Gone")
    assert list(client.watch_jobs("1")) == []


# ---------------------------------------------------------------------------- pod logs
def test_pod_logs_returns_the_lines_of_the_newest_pod(k8s):
    client, _, core = k8s
    old = core.add_pod("j1", "j1-old", phase="Failed")
    old.metadata.creation_timestamp = datetime.now(UTC) - timedelta(minutes=5)
    core.add_pod("j1", "j1-new", phase="Succeeded")
    core.logs = {"j1-old": "old line\n", "j1-new": "first\nsecond\n\nlast"}
    assert list(client.pod_logs("j1")) == ["first", "second", "", "last"]


def test_pod_logs_without_pods_raises_not_found(k8s):
    client, _, core = k8s
    core.add_pod("other", "other-aaa")
    with pytest.raises(NotFound, match="no pods found for job j1"):
        list(client.pod_logs("j1"))
    with pytest.raises(JobError, match="no pod of job j1 started within 0 seconds"):
        list(client.pod_logs("j1", follow=True, start_timeout=0))


def test_pod_logs_of_a_pending_pod_fail_with_a_clear_message(k8s):
    client, _, core = k8s
    core.add_pod("j1", "j1-aaa", phase="Pending")
    with pytest.raises(JobError, match="pod j1-aaa has not started yet"):
        list(client.pod_logs("j1"))


def test_pod_logs_follow_streams_the_lines(k8s):
    client, _, core = k8s
    core.add_pod("j1", "j1-aaa", phase="Running")
    core.logs["j1-aaa"] = "one\ntwo\n"
    assert list(client.pod_logs("j1", follow=True)) == ["one", "two"]


def test_pod_logs_follow_waits_for_a_pending_pod_to_start(k8s):
    client, _, core = k8s
    core.add_pod("j1", "j1-aaa", phase="Pending")
    core.logs["j1-aaa"] = "hello\n"
    core.schedule_phase("j1-aaa", "Running")
    assert list(client.pod_logs("j1", follow=True)) == ["hello"]


def test_pod_logs_follow_ignores_the_started_pod_of_an_earlier_attempt(k8s):
    client, _, core = k8s
    old = core.add_pod("j1", "j1-old", phase="Failed")
    old.metadata.creation_timestamp = datetime.now(UTC) - timedelta(minutes=5)
    core.add_pod("j1", "j1-new", phase="Pending")
    core.logs = {"j1-old": "old\n", "j1-new": "new\n"}
    core.schedule_phase("j1-new", "Running")
    assert list(client.pod_logs("j1", follow=True)) == ["new"]


def test_pod_logs_follow_gives_up_when_the_pod_never_starts(k8s):
    client, _, core = k8s
    core.add_pod("j1", "j1-aaa", phase="Pending")
    with pytest.raises(JobError, match="no pod of job j1 started within 0 seconds"):
        list(client.pod_logs("j1", follow=True, start_timeout=0))


@pytest.mark.parametrize("follow", [False, True])
def test_pod_logs_map_server_errors_to_unavailable(k8s, follow):
    client, _, core = k8s
    core.add_pod("j1", "j1-aaa", phase="Running")
    core.fail = ApiException(status=503, reason="down")
    with pytest.raises(Unavailable):
        list(client.pod_logs("j1", follow=follow))
    assert client.reachable is False


def test_pod_logs_map_a_dropped_connection_to_unavailable(k8s):
    client, _, core = k8s
    core.add_pod("j1", "j1-aaa", phase="Running")
    core.fail = ConnectionResetError("reset")
    with pytest.raises(Unavailable):
        list(client.pod_logs("j1", follow=True))


def _pod_json(name, phase):
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "resourceVersion": "7",
            "labels": {"job-name": "j1"},
            "creationTimestamp": "2026-11-27T10:00:00Z",
        },
        "status": {"phase": phase},
    }


class _ApiServer(BaseHTTPRequestHandler):
    """Fake API server for one Job. The pod is Pending until a watch runs."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, payload: bytes, content_type: str, chunks: list[bytes] | None = None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        if chunks is None:
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for chunk in chunks:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")
        self.close_connection = True

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/api/v1/namespaces/jobs/pods" and "watch=true" in query:
            events = [("ADDED", "Pending"), ("MODIFIED", "Running")]
            lines = [json.dumps({"type": t, "object": _pod_json("j1-aaa", p)}) for t, p in events]
            self._send(b"", "application/json", [(line + "\n").encode() for line in lines])
            self.server.started = True
        elif path == "/api/v1/namespaces/jobs/pods":
            body = {"apiVersion": "v1", "kind": "PodList", "metadata": {}, "items": []}
            body["items"] = [_pod_json("j1-aaa", "Running" if self.server.started else "Pending")]
            self._send(json.dumps(body).encode(), "application/json")
        elif path == "/api/v1/namespaces/jobs/pods/j1-aaa/log":
            if "follow=true" in query:
                self._send(b"", "text/plain", [b"one\ntw", b"o\nthree\n"])
            else:
                self._send(b"one\ntwo\nthree\n", "text/plain")
        else:
            self.send_error(404)


@pytest.fixture
def real_client():
    """K8sJobs with the real Kubernetes client. It talks to a local HTTP server."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ApiServer)
    server.started = False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = kube.Configuration(host=f"http://127.0.0.1:{server.server_port}")
    config.retries = 0
    core = kube.CoreV1Api(kube.ApiClient(config))
    yield K8sJobs(batch=None, core=core, namespace="jobs")
    server.shutdown()
    server.server_close()


def test_pod_logs_follow_works_with_the_real_client(real_client):
    # The first list shows Pending. The watch shows Running. Then the log streams.
    assert list(real_client.pod_logs("j1", follow=True, start_timeout=30)) == [
        "one",
        "two",
        "three",
    ]


def test_pod_logs_without_follow_work_with_the_real_client(real_client):
    with pytest.raises(JobError, match="has not started yet"):
        list(real_client.pod_logs("j1"))


QUOTA_BODY = (
    '{"kind":"Status","status":"Failure","message":"jobs.batch \\"q1\\" is forbidden: '
    'exceeded quota: job-api, requested: count/jobs.batch=1","reason":"Forbidden","code":403}'
)


def test_quota_rejection_maps_to_quota_exceeded(k8s, defaults):
    from jobcore.errors import QuotaExceeded

    client, batch, _ = k8s
    batch.fail = ApiException(status=403, reason="Forbidden")
    batch.fail.body = QUOTA_BODY
    with pytest.raises(QuotaExceeded):
        client.create_job(build_job("j1", "sleep 1", defaults))
    assert client.reachable is True  # The API answered. It is reachable.


def test_other_forbidden_errors_stay_internal(k8s, defaults):
    from jobcore.errors import QuotaExceeded

    client, batch, _ = k8s
    batch.fail = ApiException(status=403, reason="Forbidden")
    batch.fail.body = '{"message":"jobs.batch is forbidden: User cannot create resource"}'
    with pytest.raises(JobError) as info:
        client.create_job(build_job("j1", "sleep 1", defaults))
    assert not isinstance(info.value, QuotaExceeded)
