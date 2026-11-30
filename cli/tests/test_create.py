from jobcore.constants import ANN_COMMAND, ANN_REQUEST_HASH
from jobcore.spec import request_hash


def test_create_prints_the_assignment_message(cluster):
    result = cluster.run("create", "test-job", "--command", "sleep 60")
    assert result.exit_code == 0
    assert result.stdout == "Job test-job created\n"


def test_create_goes_through_the_api_and_the_job_carries_the_owner(cluster):
    cluster.run("create", "test-job", "-c", "sleep 60")
    (method, url, headers) = cluster.api.requests[0]
    assert (method, url) == ("POST", "http://jobs.localtest.me/jobs")
    assert headers["Authorization"] == "Bearer test-token"
    job = cluster.batch.jobs["test-job"]
    assert job.metadata.annotations[ANN_REQUEST_HASH] == request_hash("sleep 60")
    assert job.metadata.annotations[ANN_COMMAND] == "sleep 60"
    assert job.metadata.annotations["jobplatform.io/owner"] == (
        "system:serviceaccount:jobplatform-users:tester"
    )
    assert job.spec.template.spec.containers[0].command == ["sh", "-c", "sleep 60"]


def test_create_twice_with_the_same_command_is_idempotent(cluster):
    cluster.run("create", "test-job", "-c", "sleep 60")
    uid = cluster.batch.jobs["test-job"].metadata.uid
    result = cluster.run("create", "test-job", "-c", "sleep 60")
    assert result.exit_code == 0
    assert result.stdout == "Job test-job already exists, unchanged\n"
    assert list(cluster.batch.jobs) == ["test-job"]
    assert cluster.batch.jobs["test-job"].metadata.uid == uid


def test_create_with_a_different_command_fails_and_changes_nothing(cluster):
    cluster.run("create", "test-job", "-c", "sleep 60")
    result = cluster.run("create", "test-job", "-c", "sleep 61")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == "Error: job test-job already exists with a different command\n"
    assert cluster.batch.jobs["test-job"].metadata.annotations[ANN_COMMAND] == "sleep 60"


def test_create_refuses_a_name_held_by_a_job_the_platform_does_not_manage(cluster):
    cluster.add_job("foreign")
    cluster.batch.jobs["foreign"].metadata.labels = {}
    result = cluster.run("create", "foreign", "-c", "sleep 60")
    assert result.exit_code == 1
    assert result.stderr == "Error: name foreign is in use by a job this API does not manage\n"


def test_create_rejects_an_invalid_name_with_one_line(cluster):
    result = cluster.run("create", "Bad_Name", "-c", "sleep 60")
    assert result.exit_code == 1
    assert result.stderr.startswith("Error: name must consist of lowercase letters")
    assert len(result.stderr.splitlines()) == 1
    assert cluster.batch.jobs == {}


def test_create_rejects_an_empty_command(cluster):
    result = cluster.run("create", "test-job", "-c", "   ")
    assert result.exit_code == 1
    assert result.stderr == "Error: command must not be empty\n"


def test_create_without_a_command_is_a_usage_error(cluster):
    result = cluster.run("create", "test-job")
    assert result.exit_code == 2
    assert "Missing option '--command'" in result.stderr


def test_create_reports_a_lasting_kubernetes_outage_in_one_line(cluster):
    cluster.api.fail_statuses = [503] * 4
    result = cluster.run("create", "test-job", "-c", "sleep 60")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Error: Kubernetes unavailable: the Kubernetes API is unavailable, retry later\n"
    )
    assert len(cluster.api.requests) == 4
