from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from click.testing import CliRunner
from jobcore.config import JobDefaults
from jobcore.spec import build_job
from jobcore.testing import TEST_TOKEN, fake_k8s
from kubernetes import client

from fake_api import FakeJobApi
from kjob.cli import main
from kjob.state import State

NOW = datetime(2026, 11, 27, 12, 0, 0, tzinfo=UTC)


class Cluster:
    """Fake cluster, CLI state, and helpers that build test data.

    The test controls time. `now` feeds the AGE column. `clock` and `sleep` feed `kjob wait`.
    `on_sleep(count)` runs after each fake sleep. A test uses it to change the cluster.
    """

    def __init__(self) -> None:
        self.k8s, self.batch, self.core = fake_k8s("jobs")
        self.api = FakeJobApi(self.k8s)
        self.elapsed = 0.0
        self.sleeps: list[float] = []
        self.on_sleep: Callable[[int], None] = lambda count: None
        self.state = State(
            k8s=self.k8s,
            token=TEST_TOKEN,
            transport=self.api,
            kubeconfig_token=lambda context: None,
            sleep=self._sleep,
            clock=lambda: self.elapsed,
            now=lambda: NOW,
        )
        self.runner = CliRunner()

    def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.elapsed += seconds
        self.on_sleep(len(self.sleeps))

    def run(self, *args: str, env: dict | None = None):
        return self.runner.invoke(main, list(args), obj=self.state, env=env, prog_name="kjob")

    # ------------------------------------------------------------------ test data
    def add_job(self, name: str, command: str = "sleep 60", age: timedelta = timedelta(minutes=2)):
        self.k8s.create_job(build_job(name, command, JobDefaults(namespace="jobs")))
        self.batch.jobs[name].metadata.creation_timestamp = NOW - age

    def fail_job(self, name: str, reason: str | None = None) -> None:
        """Fail the job one minute after its start. The start was one minute ago."""
        self.batch.finish(name, succeeded=False)
        status = self.batch.jobs[name].status
        status.start_time = NOW - timedelta(minutes=1)
        status.conditions[0].last_transition_time = NOW
        status.conditions[0].reason = reason

    def add_pod(
        self,
        job: str,
        name: str,
        *,
        node: str = "worker-02",
        phase: str = "Running",
        restarts: int = 0,
        terminated: str | None = None,
        exit_code: int | None = None,
        message: str | None = None,
        last_terminated: str | None = None,
        waiting: str | None = None,
        age: timedelta = timedelta(minutes=1),
    ):
        pod = self.core.add_pod(
            job,
            name,
            node=node,
            phase=phase,
            restarts=restarts,
            terminated_reason=terminated,
            exit_code=exit_code,
            message=message,
        )
        pod.metadata.creation_timestamp = NOW - age
        status = pod.status.container_statuses[0]
        if last_terminated:
            status.last_state = client.V1ContainerState(
                terminated=client.V1ContainerStateTerminated(exit_code=1, reason=last_terminated)
            )
        if waiting:
            status.state = client.V1ContainerState(
                waiting=client.V1ContainerStateWaiting(reason=waiting)
            )
        return pod

    def add_event(
        self,
        involved: str,
        reason: str,
        message: str,
        type: str = "Normal",
        age: timedelta = timedelta(minutes=1),
    ) -> None:
        self.core.events.append(
            client.CoreV1Event(
                metadata=client.V1ObjectMeta(name=f"{involved}.{reason}"),
                involved_object=client.V1ObjectReference(name=involved),
                type=type,
                reason=reason,
                message=message,
                count=1,
                last_timestamp=NOW - age,
            )
        )
