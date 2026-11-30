import pytest

from jobcore.constants import ANN_COMMAND, ANN_REQUEST_HASH, LABEL_MANAGED_BY
from jobcore.errors import InvalidRequest
from jobcore.spec import build_job, request_hash, validate_command, validate_name


@pytest.mark.parametrize("name", ["a", "test-job", "job-123", "a" * 63, "0abc"])
def test_valid_names(name):
    assert validate_name(name) == name


@pytest.mark.parametrize(
    "name", ["", "Test", "-a", "a-", "a_b", "a.b", "a" * 64, "has space", None]
)
def test_invalid_names(name):
    with pytest.raises(InvalidRequest):
        validate_name(name)


@pytest.mark.parametrize("command", ["", "   ", "x" * 4097, "a\x00b"])
def test_invalid_commands(command):
    with pytest.raises(InvalidRequest):
        validate_command(command)


def test_request_hash_depends_only_on_the_command():
    assert request_hash("sleep 60") == request_hash("sleep 60")
    assert request_hash("sleep 60") != request_hash("sleep 61")


def test_build_job_sets_labels_annotations_and_command(defaults):
    job = build_job("test-job", "sleep 60", defaults)
    assert job.metadata.name == "test-job"
    assert job.metadata.namespace == "jobs"
    assert job.metadata.labels[LABEL_MANAGED_BY] == "jobplatform"
    assert job.metadata.annotations[ANN_COMMAND] == "sleep 60"
    assert job.metadata.annotations[ANN_REQUEST_HASH] == request_hash("sleep 60")
    container = job.spec.template.spec.containers[0]
    assert container.command == ["sh", "-c", "sleep 60"]


def test_build_job_applies_defaults_and_hardening(defaults):
    job = build_job("test-job", "sleep 60", defaults)
    assert job.spec.backoff_limit == 0
    assert job.spec.ttl_seconds_after_finished == 3600
    assert job.spec.active_deadline_seconds == 3600
    pod = job.spec.template.spec
    assert pod.restart_policy == "Never"
    assert pod.automount_service_account_token is False
    assert pod.service_account_name == "job-runner"
    assert pod.security_context.run_as_non_root is True
    container = pod.containers[0]
    assert container.security_context.allow_privilege_escalation is False
    assert container.security_context.read_only_root_filesystem is True
    assert container.security_context.capabilities.drop == ["ALL"]
    assert container.resources.limits["memory"] == "256Mi"
    assert container.resources.requests["cpu"] == "50m"


def test_build_job_rejects_invalid_input(defaults):
    with pytest.raises(InvalidRequest):
        build_job("Bad_Name", "sleep 1", defaults)
    with pytest.raises(InvalidRequest):
        build_job("ok", "", defaults)
