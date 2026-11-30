import base64
import json
import socket

import pytest
from lib.kube import Completed, Docker, Kube, KubeError, PodInfo, job_state


class StubRunner:
    def __init__(self, *replies):
        self.calls = []
        self.replies = list(replies)

    def __call__(self, args, timeout=None):
        self.calls.append((args, timeout))
        reply = self.replies.pop(0) if self.replies else Completed(0, "")
        return reply


def kube(*replies, **kwargs):
    runner = StubRunner(*replies)
    return Kube("jobs", runner=runner, **kwargs), runner


def test_list_jobs_selects_managed_jobs_in_the_namespace():
    k, runner = kube(Completed(0, json.dumps({"items": [{"metadata": {"name": "a"}}]})))
    assert k.list_jobs() == [{"metadata": {"name": "a"}}]
    assert runner.calls[0][0] == [
        "kubectl",
        "-n",
        "jobs",
        "get",
        "jobs",
        "-l",
        "app.kubernetes.io/managed-by=jobplatform",
        "-o",
        "json",
    ]


def test_context_is_passed_before_the_namespace():
    k, runner = kube(context="kind-jobplatform")
    k.scale("deploy/seaweedfs", 0)
    assert runner.calls[0][0][:5] == ["kubectl", "--context", "kind-jobplatform", "-n", "jobs"]


def test_failure_raises_with_command_and_stderr():
    k, _ = kube(Completed(1, "", "connection refused"))
    with pytest.raises(KubeError) as err:
        k.scale("deploy/seaweedfs", 0)
    assert "scale deploy/seaweedfs --replicas=0" in str(err.value)
    assert "connection refused" in str(err.value)


def test_api_pods_reads_ready_and_terminating():
    items = [
        {
            "metadata": {"name": "p1"},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        },
        {
            "metadata": {"name": "p2", "deletionTimestamp": "2026-11-27T10:00:00Z"},
            "status": {"conditions": [{"type": "Ready", "status": "False"}]},
        },
        {"metadata": {"name": "p3"}, "status": {}},
    ]
    k, runner = kube(Completed(0, json.dumps({"items": items})))
    assert k.api_pods() == [
        PodInfo("p1", True, False),
        PodInfo("p2", False, True),
        PodInfo("p3", False, False),
    ]
    assert "app.kubernetes.io/name=job-api,app.kubernetes.io/instance=job-api" in runner.calls[0][0]


def test_pod_metrics_goes_through_the_api_server_proxy():
    k, runner = kube(Completed(0, "jobs_completed_total 2.0\n"))
    assert k.pod_metrics("job-api-abc") == "jobs_completed_total 2.0\n"
    assert runner.calls[0][0][-3:] == [
        "get",
        "--raw",
        "/api/v1/namespaces/jobs/pods/job-api-abc:8080/proxy/metrics",
    ]


def test_secret_value_is_base64_decoded():
    encoded = base64.b64encode(b"s3cret").decode()
    k, runner = kube(Completed(0, encoded))
    assert k.secret_value("s3-credentials", "accessKey") == "s3cret"
    assert runner.calls[0][0][-4:] == [
        "secret",
        "s3-credentials",
        "-o",
        "jsonpath={.data.accessKey}",
    ]


def test_delete_pod_is_immediate_and_does_not_wait():
    k, runner = kube()
    k.delete_pod("job-api-abc")
    assert runner.calls[0][0][3:] == [
        "delete",
        "pod",
        "job-api-abc",
        "--grace-period=0",
        "--force",
        "--wait=false",
    ]


def test_scale_restart_and_rollout_status():
    k, runner = kube(Completed(0, "1"))
    assert k.replicas("deploy/seaweedfs") == 1
    k.scale("deploy/seaweedfs", 0)
    k.rollout_restart("deploy/job-api")
    k.rollout_status("deploy/job-api", timeout=90)
    verbs = [c[0][3:] for c in runner.calls]
    assert verbs == [
        ["get", "deploy/seaweedfs", "-o", "jsonpath={.spec.replicas}"],
        ["scale", "deploy/seaweedfs", "--replicas=0"],
        ["rollout", "restart", "deploy/job-api"],
        ["rollout", "status", "deploy/job-api", "--timeout=90s"],
    ]
    assert runner.calls[3][1] == 105  # the process timeout is longer than the rollout timeout


def test_api_ready_is_false_when_kubectl_fails():
    k, _ = kube(Completed(1, "", "refused"), Completed(0, "ok"))
    assert k.api_ready() is False
    assert k.api_ready() is True


def test_job_state_maps_conditions():
    done = {"status": {"conditions": [{"type": "Complete", "status": "True"}]}}
    failed = {"status": {"conditions": [{"type": "Failed", "status": "True"}]}}
    false_cond = {"status": {"conditions": [{"type": "Complete", "status": "False"}]}}
    assert job_state(done) == "Completed"
    assert job_state(failed) == "Failed"
    assert job_state(false_cond) == "Pending"
    assert job_state({"status": {"active": 1}}) == "Running"
    assert job_state({}) == "Pending"


def test_docker_exec_builds_the_command_and_raises():
    runner = StubRunner(Completed(0, "ok"), Completed(1, "", "no such container"))
    docker = Docker(runner)
    assert docker.exec("jobplatform-control-plane", "mv", "a", "b") == "ok"
    assert runner.calls[0][0] == ["docker", "exec", "jobplatform-control-plane", "mv", "a", "b"]
    with pytest.raises(KubeError, match="no such container"):
        docker.exec("x", "true")


class FakeProc:
    def __init__(self, exit_code=None):
        self.returncode = exit_code
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        pass


def test_port_forward_waits_for_the_port_and_stops_the_process():
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    port = listener.getsockname()[1]
    commands = []
    proc = FakeProc()

    def popen(cmd, **kwargs):
        commands.append(cmd)
        return proc

    k = Kube("jobs", popen=popen)
    with k.port_forward("seaweedfs", 8333, local_port=port) as local:
        assert local == port
        assert not proc.terminated
    listener.close()
    assert proc.terminated
    assert commands[0] == [
        "kubectl",
        "-n",
        "jobs",
        "port-forward",
        "svc/seaweedfs",
        f"{port}:8333",
    ]


def test_port_forward_reports_a_process_that_exits():
    proc = FakeProc(exit_code=1)
    k = Kube("jobs", popen=lambda cmd, **kw: proc)
    with pytest.raises(KubeError, match="exited with code 1"):
        with k.port_forward("seaweedfs", 8333):
            pass
    assert proc.terminated


def test_port_forward_gives_up_after_the_wait_time():
    proc = FakeProc()
    k = Kube("jobs", popen=lambda cmd, **kw: proc)
    with pytest.raises(KubeError, match="not ready after"):
        with k.port_forward("seaweedfs", 8333, wait=0.3):
            pass
    assert proc.terminated
