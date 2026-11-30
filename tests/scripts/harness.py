"""In-process stand-in for the cluster. The real API runs under real uvicorn.

Kubernetes is jobcore.testing.fake_k8s and S3 is a dict. FakeKube and FakeDocker
implement the same interfaces as lib.kube, so the scripts run unchanged.
"""

import contextlib
import threading
import time

import uvicorn
from jobapi.app import create_app
from jobapi.config import Settings
from jobapi.s3 import UploadError
from jobcore.testing import fake_k8s
from kubernetes.client import ApiClient as K8sSerializer
from kubernetes.client.exceptions import ApiException
from lib.artifacts import ArtifactError
from lib.kube import KubeError, PodInfo, free_port, port_open

MANIFEST = "/etc/kubernetes/manifests/kube-apiserver.yaml"
HELD = "/etc/kubernetes/kube-apiserver.yaml.held"


class MemoryArtifacts:
    """The API stores into it. The verifier reads from it. `up` switches the S3 outage."""

    def __init__(self) -> None:
        self.objects: dict[str, dict] = {}
        self.up = True
        self.put_calls = 0
        self._lock = threading.Lock()

    def put_result(self, name: str, uid: str, payload: dict) -> str:
        with self._lock:
            self.put_calls += 1
            if not self.up:
                raise UploadError("object store is down")
            key = f"{name}/{uid}/result.json"
            self.objects[key] = dict(payload)
            return key

    def list_keys(self, prefix: str = "") -> list[str]:
        with self._lock:
            return sorted(k for k in self.objects if k.startswith(prefix))

    def get_json(self, key: str) -> dict:
        with self._lock:
            if key not in self.objects:
                raise ArtifactError(f"read {key} failed: not found")
            return dict(self.objects[key])


class FakeKube:
    """KubeLike over the fake Kubernetes. Every call is recorded in `calls`."""

    def __init__(self, sim: "Sim") -> None:
        self.sim = sim
        self.calls: list[tuple] = []
        self.api_down = False

    def _enter(self, *call) -> None:
        self.calls.append(call)
        if self.api_down:
            raise KubeError("The connection to the server was refused")

    def list_jobs(self) -> list[dict]:
        self._enter("list_jobs")
        with self.sim.batch._lock:
            return [
                K8sSerializer().sanitize_for_serialization(j) for j in self.sim.batch.jobs.values()
            ]

    def api_pods(self) -> list[PodInfo]:
        self._enter("api_pods")
        return [PodInfo(name, True, False) for name in list(self.sim.pod_apps)]

    def pod_metrics(self, pod: str) -> str:
        self._enter("pod_metrics", pod)
        if pod not in self.sim.pod_apps:
            raise KubeError(f'pods "{pod}" not found')
        return self.sim.pod_apps[pod].state.metrics.render().decode()

    def delete_pod(self, pod: str) -> None:
        """The pod disappears. A replacement with a new name shows up one second later."""
        self._enter("delete_pod", pod)
        app = self.sim.pod_apps.pop(pod)
        threading.Timer(1.0, lambda: self.sim.pod_apps.update({f"{pod}-r": app})).start()

    def replicas(self, target: str, namespace=None) -> int:
        self._enter("replicas", target)
        return 1

    def scale(self, target: str, replicas: int, namespace=None) -> None:
        self._enter("scale", target, replicas)
        if target == "deploy/seaweedfs":
            self.sim.artifacts.up = replicas > 0

    def rollout_restart(self, target: str) -> None:
        self._enter("rollout_restart", target)

    def rollout_status(self, target: str, timeout: int = 180, namespace=None) -> None:
        self._enter("rollout_status", target, timeout)

    def create_token(self, service_account, namespace, audience="job-api", duration="2h"):
        self._enter("create_token", service_account, namespace)
        return "harness-token"

    def api_ready(self) -> bool:
        return not self.api_down


class FakeDocker:
    """Moving the manifest out stops the API server. Moving it back starts it again."""

    def __init__(self, sim: "Sim") -> None:
        self.sim = sim
        self.calls: list[tuple] = []
        self.held = False

    def exec(self, container: str, *command: str, timeout=None) -> str:
        self.calls.append((container, *command))
        if command == ("mv", MANIFEST, HELD):
            self._set_down(True)
        elif command[:2] == ("sh", "-c") and f"mv {HELD} {MANIFEST}" in command[2]:
            if self.held:
                self._set_down(False)
        return ""

    def _set_down(self, down: bool) -> None:
        self.held = down
        self.sim.kube.api_down = down
        self.sim.batch.fail = (
            ApiException(status=503, reason="Service Unavailable") if down else None
        )


class Sim:
    """Two API replicas on one fake cluster, and a driver that finishes the Jobs."""

    def __init__(self, replicas: int = 2, job_seconds: float = 0.3) -> None:
        self.k8s, self.batch, self.core = fake_k8s("jobs")
        self.artifacts = MemoryArtifacts()
        self.kube = FakeKube(self)
        self.docker = FakeDocker(self)
        self.pod_names = [f"job-api-sim-{i}" for i in range(replicas)]
        self.pod_apps: dict = {}
        self.job_seconds = job_seconds
        self.apps, self.servers, self.ports = [], [], []
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._due: dict[str, float] = {}

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.ports[0]}"

    def start(self) -> "Sim":
        for pod in self.pod_names:
            settings = Settings(
                namespace="jobs",
                s3_endpoint="http://unused",
                s3_bucket="job-artifacts",
                s3_access_key="unused",
                s3_secret_key="unused",
                pod_name=pod,
                resync_seconds=1,
                # The scripts are tested here, not authentication (application/tests does).
                auth_enabled=False,
            )
            app = create_app(settings, k8s=self.k8s, store=self.artifacts, run_watcher=True)
            port = free_port()
            config = uvicorn.Config(
                app, host="127.0.0.1", port=port, log_config=None, access_log=False
            )
            server = uvicorn.Server(config)
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            self.apps.append(app)
            self.pod_apps[pod] = app
            self.servers.append(server)
            self.ports.append(port)
            self._threads.append(thread)
        for port in self.ports:
            deadline = time.monotonic() + 10
            while not port_open(port):
                assert time.monotonic() < deadline, "uvicorn did not start"
                time.sleep(0.05)
        driver = threading.Thread(target=self._drive, daemon=True)
        driver.start()
        self._threads.append(driver)
        return self

    def _drive(self) -> None:
        """Start every new Job, then finish it after job_seconds. `exit 1` fails."""
        while not self._stop.is_set():
            now = time.monotonic()
            with self.batch._lock:
                for name, job in list(self.batch.jobs.items()):
                    if job.status.conditions:
                        continue
                    if name not in self._due:
                        self._due[name] = now + self.job_seconds
                        self.batch.set_running(name)
                    elif now >= self._due[name]:
                        command = (job.metadata.annotations or {}).get("jobplatform.io/command", "")
                        self.batch.finish(name, succeeded="exit 1" not in command)
            time.sleep(0.05)

    def stop(self) -> None:
        self._stop.set()
        for server in self.servers:
            server.should_exit = True
        for thread in self._threads:
            thread.join(timeout=10)


@contextlib.contextmanager
def running_sim(**kwargs):
    sim = Sim(**kwargs).start()
    try:
        yield sim
    finally:
        sim.stop()
