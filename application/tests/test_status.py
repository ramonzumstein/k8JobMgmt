from jobcore.spec import build_job
from jobcore.status import completion_time, is_finished, job_status, to_info


def _created(k8s, defaults, name="j1"):
    client, batch, _ = k8s
    client.create_job(build_job(name, "sleep 1", defaults))
    return client, batch


def test_new_job_is_pending(k8s, defaults):
    client, _ = _created(k8s, defaults)
    assert job_status(client.get_job("j1")) == "Pending"


def test_job_with_a_running_pod_is_running(k8s, defaults):
    client, batch = _created(k8s, defaults)
    batch.set_running("j1")
    assert job_status(client.get_job("j1")) == "Running"


def test_active_pod_that_is_not_ready_is_pending(k8s, defaults):
    from kubernetes import client as kube

    client, batch = _created(k8s, defaults)
    batch.jobs["j1"].status = kube.V1JobStatus(active=1, ready=0)
    assert job_status(client.get_job("j1")) == "Pending"


def test_complete_condition_is_completed(k8s, defaults):
    client, batch = _created(k8s, defaults)
    batch.finish("j1", succeeded=True)
    job = client.get_job("j1")
    assert job_status(job) == "Completed"
    assert is_finished(job)
    assert completion_time(job) is not None


def test_failed_condition_is_failed_and_has_a_completion_time(k8s, defaults):
    client, batch = _created(k8s, defaults)
    batch.finish("j1", succeeded=False)
    job = client.get_job("j1")
    assert job_status(job) == "Failed"
    assert completion_time(job) is not None


def test_to_info_formats_timestamps_as_utc(k8s, defaults):
    client, batch = _created(k8s, defaults)
    batch.finish("j1")
    data = to_info(client.get_job("j1")).to_dict()
    assert data["name"] == "j1"
    assert data["command"] == "sleep 1"
    assert data["status"] == "Completed"
    assert data["completionTime"].endswith("Z")
    assert data["uid"]
