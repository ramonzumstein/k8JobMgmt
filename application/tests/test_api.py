import json
import logging

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from jobapi.app import create_app
from jobcore.config import JobDefaults
from jobcore.testing import TEST_TOKEN

AUTH = {"Authorization": f"Bearer {TEST_TOKEN}"}


@pytest.fixture
def api(k8s, settings, store):
    app = create_app(settings, k8s=k8s[0], store=store, run_watcher=False)
    return TestClient(app, raise_server_exceptions=False, headers=AUTH), k8s, app


def test_create_returns_201_with_location_and_the_job(api):
    http, _, _ = api
    r = http.post("/jobs", json={"name": "test-job", "command": "sleep 60"})
    assert r.status_code == 201
    assert r.headers["location"] == "/jobs/test-job"
    body = r.json()
    assert body["name"] == "test-job" and body["status"] == "Pending"
    assert body["command"] == "sleep 60"
    assert set(body) == {
        "name",
        "uid",
        "status",
        "command",
        "createdAt",
        "startTime",
        "completionTime",
        "owner",
    }
    assert body["owner"] == "system:serviceaccount:jobplatform-users:tester"


def test_retry_returns_200_with_the_same_job(api):
    http, _, _ = api
    first = http.post("/jobs", json={"name": "test-job", "command": "sleep 60"}).json()
    r = http.post("/jobs", json={"name": "test-job", "command": "sleep 60"})
    assert r.status_code == 200
    assert r.json()["uid"] == first["uid"]
    assert "location" not in r.headers


def test_same_name_different_command_is_409_with_an_error_body(api):
    http, _, _ = api
    http.post("/jobs", json={"name": "test-job", "command": "sleep 60"})
    r = http.post("/jobs", json={"name": "test-job", "command": "sleep 61"})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "conflict"


@pytest.mark.parametrize(
    "body",
    [
        {"name": "Bad_Name", "command": "sleep 1"},
        {"name": "ok", "command": ""},
        {"name": "ok", "command": "x" * 5000},
        {"name": "ok"},
        {"command": "sleep 1"},
        {"name": 5, "command": "sleep 1"},
    ],
)
def test_invalid_requests_are_400_and_counted_as_rejections(api, body):
    http, _, app = api
    r = http.post("/jobs", json=body)
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_request"
    assert app.state.metrics.submission_rejected.labels("invalid")._value.get() == 1


def test_malformed_json_is_400(api):
    http, _, _ = api
    r = http.post("/jobs", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 400


def test_kubernetes_outage_is_503_with_retry_after_and_is_counted(api):
    http, (_, batch, _), app = api
    batch.fail = ApiException(status=503, reason="down")
    r = http.post("/jobs", json={"name": "j1", "command": "sleep 1"})
    assert r.status_code == 503
    assert r.headers["retry-after"] == "5"
    assert r.json()["error"]["code"] == "unavailable"
    assert app.state.metrics.submission_errors.labels("k8s_unavailable")._value.get() == 1
    batch.fail = None
    assert http.post("/jobs", json={"name": "j1", "command": "sleep 1"}).status_code == 201


def test_missing_permissions_are_500_not_503(api):
    http, (_, batch, _), app = api
    batch.fail = ApiException(status=403, reason="Forbidden")
    r = http.post("/jobs", json={"name": "j1", "command": "sleep 1"})
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal"
    assert app.state.metrics.submission_errors.labels("internal")._value.get() == 1


def test_list_get_and_delete(api):
    http, _, _ = api
    http.post("/jobs", json={"name": "a", "command": "sleep 1"})
    http.post("/jobs", json={"name": "b", "command": "sleep 1"})
    items = http.get("/jobs").json()["items"]
    assert {i["name"] for i in items} == {"a", "b"}
    assert http.get("/jobs/a").json()["name"] == "a"
    assert http.delete("/jobs/a").status_code == 204
    assert http.get("/jobs/a").status_code == 404
    assert http.delete("/jobs/a").status_code == 404
    assert http.get("/jobs/a").json()["error"]["code"] == "not_found"


def test_names_that_cannot_exist_are_404(api):
    http, _, _ = api
    assert http.get("/jobs/Not_Valid").status_code == 404
    assert http.delete("/jobs/Not_Valid").status_code == 404


def test_outage_on_reads_is_503(api):
    http, (_, batch, _), _ = api
    batch.fail = ApiException(status=500, reason="boom")
    assert http.get("/jobs").status_code == 503
    assert http.get("/jobs/a").status_code == 503


def test_health_does_not_call_kubernetes_and_survives_an_outage(api):
    http, (_, batch, _), _ = api
    batch.fail = ApiException(status=503, reason="down")
    before = len(batch.calls)
    assert http.get("/health").json() == {"status": "ok"}
    assert len(batch.calls) == before


def test_health_fails_when_the_watcher_thread_is_gone(k8s, settings, store):
    app = create_app(settings, k8s=k8s[0], store=store, run_watcher=True)
    # No lifespan. The thread never starts.
    http = TestClient(app, raise_server_exceptions=False, headers=AUTH)
    assert http.get("/health").status_code == 503


def test_health_is_ok_while_the_watcher_runs_even_during_an_outage(k8s, settings, store):
    app = create_app(settings, k8s=k8s[0], store=store, run_watcher=True)
    k8s[1].fail = ApiException(status=503, reason="down")
    with TestClient(app, raise_server_exceptions=False, headers=AUTH) as http:
        assert http.get("/health").status_code == 200
        assert app.state.watcher_thread.is_alive()
        assert http.post("/jobs", json={"name": "j1", "command": "x"}).status_code == 503
        assert http.get("/health").status_code == 200
    assert not app.state.watcher_thread.is_alive()  # The shutdown hook stopped it.


def test_metrics_endpoint_exposes_all_documented_series(api):
    http, _, _ = api
    http.post("/jobs", json={"name": "a", "command": "sleep 1"})
    http.get("/jobs/a")
    text = http.get("/metrics").text
    for name in (
        "jobs_submitted_total 1.0",
        "jobs_completed_total",
        "jobs_failed_total",
        "job_submission_errors_total",
        "job_submission_rejected_total",
        "s3_upload_errors_total",
        "k8s_api_reachable 1.0",
        'http_request_duration_seconds_count{method="GET",route="/jobs/{name}",status="200"} 1.0',
        'http_request_duration_seconds_bucket{le="0.5",method="POST",route="/jobs",status="201"}',
    ):
        assert name in text, name


def test_unknown_routes_are_labelled_without_unbounded_cardinality(api):
    http, _, _ = api
    http.get("/nope/1")
    http.get("/nope/2")
    text = http.get("/metrics").text
    assert 'route="unmatched",status="404"} 2.0' in text


def test_k8s_gauge_follows_reachability(api):
    http, (_, batch, _), _ = api
    batch.fail = ApiException(status=503, reason="down")
    http.get("/jobs")
    assert "k8s_api_reachable 0.0" in http.get("/metrics").text
    batch.fail = None
    http.get("/jobs")
    assert "k8s_api_reachable 1.0" in http.get("/metrics").text


def test_request_id_is_returned_and_echoed(api):
    http, _, _ = api
    assert http.get("/health").headers["x-request-id"]
    assert (
        http.get("/health", headers={"x-request-id": "abc123"}).headers["x-request-id"] == "abc123"
    )


def test_requests_are_logged_as_json_with_the_request_id(api, caplog):
    from jobapi.logging_setup import JsonFormatter

    http, _, _ = api
    with caplog.at_level(logging.INFO, logger="jobapi.app"):
        http.get("/health", headers={"x-request-id": "rid-1"})
    record = next(r for r in caplog.records if r.getMessage() == "request")
    line = json.loads(JsonFormatter().format(record))
    assert line["route"] == "/health" and line["status"] == 200
    assert line["level"] == "INFO" and "duration_ms" in line


def test_quota_rejection_is_429_with_retry_after(api):
    http, (_, batch, _), app = api
    batch.fail = ApiException(status=403, reason="Forbidden")
    batch.fail.body = '{"message":"jobs.batch \\"j1\\" is forbidden: exceeded quota: job-api"}'
    r = http.post("/jobs", json={"name": "j1", "command": "sleep 1"})
    assert r.status_code == 429
    assert r.headers["retry-after"] == "10"
    assert r.json()["error"]["code"] == "quota_exceeded"
    assert app.state.metrics.submission_rejected.labels("quota")._value.get() == 1


def test_shutdown_releases_claims_of_this_replica(k8s, settings, store):
    from jobcore.constants import ANN_CLAIMED_AT, ANN_CLAIMED_BY
    from jobcore.spec import build_job

    client, batch, _ = k8s
    client.create_job(build_job("j1", "sleep 1", JobDefaults(namespace="jobs")))
    batch.finish("j1")
    client.patch_annotations("j1", {ANN_CLAIMED_BY: settings.pod_name, ANN_CLAIMED_AT: "1"})
    app = create_app(settings, k8s=client, store=FailingStore(), run_watcher=True)
    with TestClient(app, raise_server_exceptions=False, headers=AUTH):
        pass
    assert ANN_CLAIMED_BY not in client.get_job("j1").metadata.annotations


class FailingStore:
    """S3 is down. The claim stays unfinalized until shutdown."""

    def put_result(self, name, uid, payload):
        from jobapi.s3 import UploadError

        raise UploadError("down")


def test_health_and_metrics_answer_while_kubernetes_calls_block_every_worker(k8s, settings, store):
    """A hanging API server must not starve the probes (D19)."""
    import threading
    import time

    client, batch, _ = k8s
    release = threading.Event()
    real_list = batch.list_namespaced_job

    def hanging_list(*args, **kwargs):
        release.wait(10)
        return real_list(*args, **kwargs)

    batch.list_namespaced_job = hanging_list
    app = create_app(settings, k8s=client, store=store, run_watcher=False)
    with TestClient(app, raise_server_exceptions=False, headers=AUTH) as http:
        # AnyIO runs sync routes in a pool of 40 threads. Block more than that.
        blockers = [
            threading.Thread(target=lambda: http.get("/jobs"), daemon=True) for _ in range(45)
        ]
        for t in blockers:
            t.start()
        time.sleep(0.5)  # Let the blocked requests take every worker thread.
        try:
            started = time.monotonic()
            assert http.get("/health").status_code == 200
            assert http.get("/metrics").status_code == 200
            assert time.monotonic() - started < 2.0
        finally:
            release.set()
            for t in blockers:
                t.join(15)
