"""kubectl and docker wrappers for test scripts.

The application never runs kubectl. These scripts do, as test tools.
The runner is injectable, so tests stub it and no cluster is needed.
"""

import base64
import contextlib
import json
import socket
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Protocol

MANAGED_SELECTOR = "app.kubernetes.io/managed-by=jobplatform"
API_SELECTOR = "app.kubernetes.io/name=job-api,app.kubernetes.io/instance=job-api"
API_METRICS_PORT = 8080


class KubeError(Exception):
    """A kubectl or docker call failed. The message holds the command and stderr."""


@dataclass
class Completed:
    returncode: int
    stdout: str = ""
    stderr: str = ""


Runner = Callable[[list[str], float | None], Completed]


def subprocess_runner(args: list[str], timeout: float | None = None) -> Completed:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return Completed(124, "", f"timed out after {timeout}s")
    except FileNotFoundError:
        return Completed(127, "", f"{args[0]}: command not found")
    return Completed(proc.returncode, proc.stdout, proc.stderr)


@dataclass(frozen=True)
class PodInfo:
    name: str
    ready: bool
    terminating: bool


class KubeLike(Protocol):
    """What the verifier and the scenarios need. Tests implement it in memory."""

    def list_jobs(self) -> list[dict]: ...
    def api_pods(self) -> list[PodInfo]: ...
    def pod_metrics(self, pod: str) -> str: ...
    def delete_pod(self, pod: str) -> None: ...
    def replicas(self, target: str, namespace: str | None = None) -> int: ...
    def scale(self, target: str, replicas: int, namespace: str | None = None) -> None: ...
    def rollout_restart(self, target: str) -> None: ...
    def rollout_status(self, target: str, timeout: int, namespace: str | None = None) -> None: ...


def job_state(job: dict) -> str:
    """Pending, Running, Completed or Failed, from the Job status like the API maps it."""
    status = job.get("status") or {}
    for cond in status.get("conditions") or []:
        if cond.get("status") == "True" and cond.get("type") == "Complete":
            return "Completed"
        if cond.get("status") == "True" and cond.get("type") == "Failed":
            return "Failed"
    return "Running" if status.get("active") or status.get("ready") else "Pending"


class Kube:
    def __init__(
        self,
        namespace: str = "jobs",
        context: str | None = None,
        runner: Runner = subprocess_runner,
        popen: Callable = subprocess.Popen,
        kubectl: str = "kubectl",
    ) -> None:
        self.namespace = namespace
        self.context = context
        self._runner = runner
        self._popen = popen
        self._kubectl = kubectl

    def _base(self, namespace: str | None = None) -> list[str]:
        args = [self._kubectl]
        if self.context:
            args += ["--context", self.context]
        return args + ["-n", namespace or self.namespace]

    def run(self, *args: str, timeout: float | None = 60, namespace: str | None = None) -> str:
        cmd = self._base(namespace) + list(args)
        done = self._runner(cmd, timeout)
        if done.returncode != 0:
            raise KubeError(f"{' '.join(cmd)} failed ({done.returncode}): {done.stderr.strip()}")
        return done.stdout

    # ------------------------------------------------------------------ reads
    def list_jobs(self) -> list[dict]:
        out = self.run("get", "jobs", "-l", MANAGED_SELECTOR, "-o", "json")
        return json.loads(out)["items"]

    def api_pods(self) -> list[PodInfo]:
        out = self.run("get", "pods", "-l", API_SELECTOR, "-o", "json")
        pods = []
        for item in json.loads(out)["items"]:
            conds = (item.get("status") or {}).get("conditions") or []
            ready = any(c["type"] == "Ready" and c["status"] == "True" for c in conds)
            terminating = bool(item["metadata"].get("deletionTimestamp"))
            pods.append(PodInfo(item["metadata"]["name"], ready, terminating))
        return pods

    def pod_metrics(self, pod: str) -> str:
        """Read /metrics of one pod through the API server proxy. No port-forward needed."""
        path = f"/api/v1/namespaces/{self.namespace}/pods/{pod}:{API_METRICS_PORT}/proxy/metrics"
        return self.run("get", "--raw", path)

    def secret_value(self, secret: str, key: str, namespace: str | None = None) -> str:
        out = self.run(
            "get", "secret", secret, "-o", f"jsonpath={{.data.{key}}}", namespace=namespace
        )
        return base64.b64decode(out).decode()

    def create_token(
        self, service_account: str, namespace: str, audience: str = "job-api", duration="2h"
    ) -> str:
        """A ServiceAccount token for the job API (TokenRequest through kubectl)."""
        out = self.run(
            "create", "token", service_account, f"--audience={audience}",
            f"--duration={duration}", namespace=namespace,
        )  # fmt: skip
        return out.strip()

    def replicas(self, target: str, namespace: str | None = None) -> int:
        out = self.run("get", target, "-o", "jsonpath={.spec.replicas}", namespace=namespace)
        return int(out)

    def api_ready(self) -> bool:
        try:
            self.run("get", "--raw", "/readyz", timeout=10)
        except KubeError:
            return False
        return True

    # ------------------------------------------------------------------ writes
    def delete_pod(self, pod: str) -> None:
        # Immediate delete. It is the closest kubectl gets to a crash.
        self.run("delete", "pod", pod, "--grace-period=0", "--force", "--wait=false")

    def scale(self, target: str, replicas: int, namespace: str | None = None) -> None:
        self.run("scale", target, f"--replicas={replicas}", namespace=namespace)

    def rollout_restart(self, target: str) -> None:
        self.run("rollout", "restart", target)

    def rollout_status(self, target: str, timeout: int = 180, namespace: str | None = None) -> None:
        self.run(
            "rollout", "status", target, f"--timeout={timeout}s", timeout=timeout + 15,
            namespace=namespace,
        )  # fmt: skip

    # ------------------------------------------------------------------ port-forward
    @contextlib.contextmanager
    def port_forward(
        self,
        service: str,
        remote_port: int,
        local_port: int = 0,
        wait: float = 20.0,
        namespace: str | None = None,
    ) -> Iterator[int]:
        """Forward a Service port to localhost. Yields the local port."""
        local_port = local_port or free_port()
        cmd = self._base(namespace) + [
            "port-forward", f"svc/{service}", f"{local_port}:{remote_port}"
        ]  # fmt: skip
        proc = self._popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + wait
            while not port_open(local_port):
                if proc.poll() is not None:
                    raise KubeError(f"{' '.join(cmd)} exited with code {proc.returncode}")
                if time.monotonic() > deadline:
                    raise KubeError(f"port-forward to svc/{service} not ready after {wait}s")
                time.sleep(0.1)
            yield local_port
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


class Docker:
    """Only `docker exec` into a Kind node container is needed."""

    def __init__(self, runner: Runner = subprocess_runner) -> None:
        self._runner = runner

    def exec(self, container: str, *command: str, timeout: float | None = 60) -> str:
        cmd = ["docker", "exec", container, *command]
        done = self._runner(cmd, timeout)
        if done.returncode != 0:
            raise KubeError(f"{' '.join(cmd)} failed ({done.returncode}): {done.stderr.strip()}")
        return done.stdout


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False
