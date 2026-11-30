import threading

import pytest
from kubernetes.client.exceptions import ApiException

from jobapi.service import JobService
from jobcore.errors import Conflict, InvalidRequest, JobError, NotFound, Unavailable
from jobcore.spec import build_job


@pytest.fixture
def service(k8s, defaults, metrics):
    return JobService(k8s[0], defaults, metrics)


def _value(counter, **labels):
    return counter.labels(**labels)._value.get() if labels else counter._value.get()


def test_first_create_returns_created_and_counts_a_submission(service, metrics):
    info, created = service.create("j1", "sleep 1")
    assert created is True
    assert info.name == "j1" and info.status == "Pending"
    assert _value(metrics.jobs_submitted) == 1


def test_retry_with_the_same_command_returns_the_existing_job(service, metrics):
    first, _ = service.create("j1", "sleep 1")
    second, created = service.create("j1", "sleep 1")
    assert created is False
    assert second.uid == first.uid
    assert _value(metrics.jobs_submitted) == 1  # A retry is not a new submission.


def test_same_name_with_a_different_command_conflicts(service, metrics):
    service.create("j1", "sleep 1")
    with pytest.raises(Conflict):
        service.create("j1", "sleep 2")
    assert _value(metrics.submission_rejected, reason="conflict") == 1
    assert _value(metrics.submission_errors, reason="k8s_unavailable") == 0


def test_invalid_request_is_rejected_and_counted(service, metrics):
    with pytest.raises(InvalidRequest):
        service.create("Bad_Name", "sleep 1")
    assert _value(metrics.submission_rejected, reason="invalid") == 1


def test_kubernetes_outage_is_a_platform_error(service, k8s, metrics):
    k8s[1].fail = ApiException(status=503, reason="down")
    with pytest.raises(Unavailable):
        service.create("j1", "sleep 1")
    assert _value(metrics.submission_errors, reason="k8s_unavailable") == 1
    assert _value(metrics.jobs_submitted) == 0


def test_unexpected_kubernetes_error_is_counted_as_internal(service, k8s, metrics):
    k8s[1].fail = ApiException(status=403, reason="Forbidden")
    with pytest.raises(JobError):
        service.create("j1", "sleep 1")
    assert _value(metrics.submission_errors, reason="internal") == 1


def test_retry_after_an_outage_creates_exactly_one_job(service, k8s):
    client, batch, _ = k8s
    batch.fail = ApiException(status=503, reason="down")
    with pytest.raises(Unavailable):
        service.create("j1", "sleep 1")
    batch.fail = None
    _, created = service.create("j1", "sleep 1")
    assert created is True
    assert len(client.list_jobs()) == 1


def test_concurrent_identical_requests_create_one_job(service, k8s):
    results, errors = [], []

    def submit():
        try:
            results.append(service.create("j1", "sleep 1"))
        except Exception as exc:  # pragma: no cover. The assert below shows it.
            errors.append(exc)

    threads = [threading.Thread(target=submit) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sum(1 for _, created in results if created) == 1
    assert len({info.uid for info, _ in results}) == 1
    assert len(k8s[0].list_jobs()) == 1


def test_a_job_the_api_does_not_manage_blocks_the_name(service, k8s, defaults):
    client, batch, _ = k8s
    foreign = build_job("j1", "sleep 1", defaults)
    foreign.metadata.labels = {}
    batch.create_namespaced_job("jobs", foreign)
    with pytest.raises(Conflict):
        service.create("j1", "sleep 1")


def test_job_deleted_between_create_and_read_is_recreated(service, k8s, monkeypatch):
    client, batch, _ = k8s
    service.create("j1", "sleep 1")
    real_get = client.get_job
    calls = {"n": 0}

    def get_then_vanish(name):
        calls["n"] += 1
        if calls["n"] == 1:
            batch.jobs.pop(name)  # The TTL controller removed it.
            raise NotFound("gone")
        return real_get(name)

    monkeypatch.setattr(client, "get_job", get_then_vanish)
    _, created = service.create("j1", "sleep 1")
    assert created is True


def test_get_list_and_delete(service):
    service.create("a", "sleep 1")
    service.create("b", "sleep 1")
    assert {i.name for i in service.list()} == {"a", "b"}
    assert service.get("a").name == "a"
    service.delete("a")
    with pytest.raises(NotFound):
        service.get("a")
    with pytest.raises(NotFound):
        service.delete("a")


def test_invalid_names_are_not_found_not_errors(service):
    with pytest.raises(NotFound):
        service.get("Not Valid")
    with pytest.raises(NotFound):
        service.delete("x" * 100)


def test_quota_rejection_is_counted_as_a_client_rejection(service, k8s, metrics):
    from jobcore.errors import QuotaExceeded

    k8s[1].fail = ApiException(status=403, reason="Forbidden")
    k8s[1].fail.body = '{"message":"jobs.batch \\"j1\\" is forbidden: exceeded quota: job-api"}'
    with pytest.raises(QuotaExceeded):
        service.create("j1", "sleep 1")
    assert _value(metrics.submission_rejected, reason="quota") == 1
    assert _value(metrics.submission_errors, reason="internal") == 0


def test_retry_while_the_job_is_being_deleted_conflicts(service, k8s, metrics):
    from datetime import UTC, datetime

    service.create("j1", "sleep 1")
    k8s[1].jobs["j1"].metadata.deletion_timestamp = datetime.now(UTC)  # foreground delete
    with pytest.raises(Conflict, match="being deleted"):
        service.create("j1", "sleep 1")
    assert _value(metrics.submission_rejected, reason="conflict") == 1
