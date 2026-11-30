"""Authentication and authorization (D23), and the request limits of the API (D20)."""

import dataclasses

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from jobapi.app import MAX_BODY_BYTES, create_app
from jobapi.auth import Authenticator
from jobapi.config import ConfigError, Settings
from jobapi.metrics import Metrics
from jobcore.constants import ANN_OWNER, LABEL_OWNER
from jobcore.errors import Forbidden, Unauthenticated
from jobcore.spec import owner_label
from jobcore.testing import TEST_TOKEN, TEST_USER

AUTH = {"Authorization": f"Bearer {TEST_TOKEN}"}
BODY = {"name": "test-job", "command": "sleep 60"}


@pytest.fixture
def app_parts(k8s, settings, store):
    app = create_app(settings, k8s=k8s[0], store=store, run_watcher=False)
    return TestClient(app, raise_server_exceptions=False), k8s, app


def failures(app, reason):
    return app.state.metrics.auth_failures.labels(reason)._value.get()


# ---------------------------------------------------------------------- authentication
def test_a_request_without_a_token_is_401_with_a_bearer_challenge(app_parts):
    http, k8s, app = app_parts
    r = http.post("/jobs", json=BODY)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == 'Bearer realm="job-api"'
    assert r.json()["error"]["code"] == "unauthenticated"
    assert k8s[1].jobs == {}
    assert failures(app, "missing") == 1


def test_an_unknown_token_is_401(app_parts):
    http, _, app = app_parts
    r = http.get("/jobs", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401
    assert failures(app, "invalid") == 1


def test_a_token_for_another_audience_is_401(app_parts):
    http, k8s, _ = app_parts
    k8s[0]._authn.add_token("kube-token", "alice", [], audiences=["https://kubernetes.default.svc"])
    assert http.get("/jobs", headers={"Authorization": "Bearer kube-token"}).status_code == 401


def test_a_non_bearer_scheme_is_401(app_parts):
    http, _, _ = app_parts
    assert http.get("/jobs", headers={"Authorization": "Basic dXNlcjpwdw=="}).status_code == 401


def test_health_and_metrics_need_no_token(app_parts):
    http, _, _ = app_parts
    assert http.get("/health").status_code == 200
    assert http.get("/metrics").status_code == 200


# ---------------------------------------------------------------------- authorization
@pytest.mark.parametrize(
    ("method", "path", "verb"),
    [
        ("post", "/jobs", "create"),
        ("get", "/jobs", "list"),
        ("get", "/jobs/test-job", "get"),
        ("delete", "/jobs/test-job", "delete"),
    ],
)
def test_each_route_checks_its_own_verb(app_parts, method, path, verb):
    http, k8s, app = app_parts
    auth = k8s[0]._authn
    auth.add_token("viewer", "bob", ["viewers"])
    auth.grants.update({("viewers", v) for v in ("create", "delete", "get", "list") if v != verb})
    kwargs = {"json": BODY} if method == "post" else {}
    r = getattr(http, method)(path, headers={"Authorization": "Bearer viewer"}, **kwargs)
    assert r.status_code == 403
    assert r.json()["error"] == {
        "code": "forbidden",
        "message": f"bob may not {verb} jobs.jobplatform.io",
    }
    assert failures(app, "forbidden") == 1


def test_the_access_review_names_the_virtual_resource_in_the_job_namespace(k8s):
    k8s_jobs = k8s[0]
    seen = []
    original = k8s_jobs._authz.create_subject_access_review

    def spy(body, **kw):
        seen.append(body.spec.resource_attributes)
        return original(body, **kw)

    k8s_jobs._authz.create_subject_access_review = spy
    Authenticator(k8s_jobs, Metrics(), "job-api").authorize(f"Bearer {TEST_TOKEN}", "create")
    (attrs,) = seen
    assert (attrs.group, attrs.resource, attrs.verb, attrs.namespace) == (
        "jobplatform.io",
        "jobs",
        "create",
        "jobs",
    )


def test_the_owner_is_stored_on_the_job_and_returned(app_parts):
    http, k8s, _ = app_parts
    body = http.post("/jobs", json=BODY, headers=AUTH).json()
    job = k8s[1].jobs["test-job"]
    assert body["owner"] == TEST_USER
    assert job.metadata.annotations[ANN_OWNER] == TEST_USER
    assert job.metadata.labels[LABEL_OWNER] == "system.serviceaccount.jobplatform-users.tester"


# ---------------------------------------------------------------------- outage and cache
def test_an_unreachable_api_server_during_authentication_is_503(app_parts):
    http, k8s, app = app_parts
    k8s[0]._authn.fail = ApiException(status=503, reason="Service Unavailable")
    r = http.get("/jobs", headers=AUTH)
    assert r.status_code == 503
    assert r.headers["retry-after"] == "5"
    assert failures(app, "unavailable") == 1


def test_results_are_cached_for_the_cache_time(k8s):
    now = [0.0]
    auth = Authenticator(k8s[0], Metrics(), "job-api", cache_seconds=30, clock=lambda: now[0])
    fake = k8s[0]._authn
    for _ in range(3):
        auth.authorize(f"Bearer {TEST_TOKEN}", "list")
    assert fake.reviews == ["token", "access"]
    now[0] = 31
    auth.authorize(f"Bearer {TEST_TOKEN}", "list")
    assert fake.reviews == ["token", "access", "token", "access"]


def test_a_denied_token_is_cached_too(k8s):
    auth = Authenticator(k8s[0], Metrics(), "job-api")
    for _ in range(2):
        with pytest.raises(Unauthenticated):
            auth.authorize("Bearer nope", "list")
    assert k8s[0]._authn.reviews == ["token"]


def test_a_revoked_grant_takes_effect_after_the_cache_time(k8s):
    now = [0.0]
    auth = Authenticator(k8s[0], Metrics(), "job-api", cache_seconds=30, clock=lambda: now[0])
    auth.authorize(f"Bearer {TEST_TOKEN}", "delete")
    k8s[0]._authn.grants.discard(("system:serviceaccounts:jobplatform-users", "delete"))
    auth.authorize(f"Bearer {TEST_TOKEN}", "delete")  # still cached
    now[0] = 31
    with pytest.raises(Forbidden):
        auth.authorize(f"Bearer {TEST_TOKEN}", "delete")


def test_disabled_authentication_accepts_anonymous_requests(k8s, settings, store):
    app = create_app(
        dataclasses.replace(settings, auth_enabled=False), k8s=k8s[0], store=store,
        run_watcher=False,
    )  # fmt: skip
    http = TestClient(app, raise_server_exceptions=False)
    r = http.post("/jobs", json=BODY)
    assert r.status_code == 201
    assert r.json()["owner"] is None
    assert ANN_OWNER not in k8s[1].jobs["test-job"].metadata.annotations


# ---------------------------------------------------------------------- request limits
def test_unknown_fields_are_rejected(app_parts):
    http, k8s, _ = app_parts
    r = http.post("/jobs", json={**BODY, "image": "alpine"}, headers=AUTH)
    assert r.status_code == 400
    assert r.json()["error"]["message"] == "image: Extra inputs are not permitted"
    assert k8s[1].jobs == {}


def test_a_body_over_the_limit_is_413_without_the_ingress(app_parts):
    http, k8s, _ = app_parts
    big = {"name": "big", "command": "a" * (MAX_BODY_BYTES + 1)}
    r = http.post("/jobs", json=big, headers=AUTH)
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"
    assert k8s[1].jobs == {}


def test_a_valid_client_request_id_is_kept_and_an_odd_one_replaced(app_parts):
    http, _, _ = app_parts
    assert http.get("/health", headers={"X-Request-ID": "abc-123"}).headers["x-request-id"] == (
        "abc-123"
    )
    odd = http.get("/health", headers={"X-Request-ID": "x" * 200}).headers["x-request-id"]
    assert len(odd) == 32 and odd != "x" * 200
    spaced = http.get("/health", headers={"X-Request-ID": "a b\tc"}).headers["x-request-id"]
    assert " " not in spaced


# ---------------------------------------------------------------------- settings and spec
BASE_ENV = {
    "JOB_NAMESPACE": "jobs",
    "S3_ENDPOINT": "http://s3",
    "S3_BUCKET": "b",
    "S3_ACCESS_KEY": "a",
    "S3_SECRET_KEY": "s",
}


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("RESYNC_SECONDS", "abc", "RESYNC_SECONDS must be an integer, got 'abc'"),
        ("AUTH_ENABLED", "maybe", "AUTH_ENABLED must be true or false, got 'maybe'"),
    ],
)
def test_bad_settings_give_a_clear_config_error(key, value, message):
    with pytest.raises(ConfigError, match=message):
        Settings.from_env({**BASE_ENV, key: value})


def test_job_resources_and_tmp_limit_come_from_the_settings(k8s, settings, store):
    custom = dataclasses.replace(
        settings, job_cpu_limit="2", job_memory_limit="1Gi", job_tmp_size_limit="10Mi"
    )
    app = create_app(custom, k8s=k8s[0], store=store, run_watcher=False)
    TestClient(app, headers=AUTH).post("/jobs", json=BODY)
    pod = k8s[1].jobs["test-job"].spec.template.spec
    assert pod.containers[0].resources.limits == {"cpu": "2", "memory": "1Gi"}
    assert pod.volumes[0].empty_dir.size_limit == "10Mi"


def test_owner_labels_are_valid_label_values():
    assert owner_label("system:serviceaccount:jobplatform-users:alice") == (
        "system.serviceaccount.jobplatform-users.alice"
    )
    long = owner_label("oidc:" + "x" * 100 + "@example.com")
    assert len(long) <= 63 and long[0].isalnum() and long[-1].isalnum()
    assert owner_label(":::") == "unknown"


def test_a_rejected_token_is_cached_for_a_short_time_only(k8s):
    now = [0.0]
    auth = Authenticator(k8s[0], Metrics(), "job-api", cache_seconds=30, clock=lambda: now[0])
    with pytest.raises(Unauthenticated):
        auth.authorize("Bearer late", "list")
    k8s[0]._authn.add_token("late", "carol", ["system:serviceaccounts:jobplatform-users"])
    now[0] = 6  # the negative entry lives 5 s, not 30 s
    assert auth.authorize("Bearer late", "list").user == "carol"


def test_a_flood_of_tokens_evicts_the_oldest_entries_not_everything(k8s, monkeypatch):
    import jobapi.auth as auth_module

    monkeypatch.setattr(auth_module, "MAX_CACHE_ENTRIES", 20)
    auth = Authenticator(k8s[0], Metrics(), "job-api")
    auth.authorize(f"Bearer {TEST_TOKEN}", "list")
    for i in range(10):
        with pytest.raises(Unauthenticated):
            auth.authorize(f"Bearer junk-{i}", "list")
    for i in range(10, 40):
        with pytest.raises(Unauthenticated):
            auth.authorize(f"Bearer junk-{i}", "list")
    # Bounded, and never emptied in one go: the newest entries survive.
    assert 0 < len(auth._who) <= 20
    assert any(entry[1] is None for entry in auth._who.values())
