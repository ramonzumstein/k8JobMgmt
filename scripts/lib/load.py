"""Load generation shared by stress.py and chaos.py."""

import random
import secrets
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from lib.api import ApiClient, Result
from lib.kube import KubeError, KubeLike, job_state
from lib.tracker import Tracker
from lib.verify import FINISHED, Check

RETRY_AFTER_CAP_SECONDS = 2.0


def new_run_id() -> str:
    return secrets.token_hex(3)


def submit(
    client: ApiClient,
    tracker: Tracker,
    name: str,
    command: str,
    attempts: int = 1,
    backoff: float = 0.5,
    stop: threading.Event | None = None,
    sleep: Callable[[float], None] = time.sleep,
    phase: str = "load",
) -> Result:
    """POST one job. Retry the same name on errors. Every attempt is recorded."""
    tracker.attempt(name)
    result = client.create_job(name, command, phase=phase)
    for _ in range(attempts - 1):
        if _accepted(tracker, result, name, command) or (stop and stop.is_set()):
            break
        retry_after = _retry_after(result)
        sleep(min(retry_after, RETRY_AFTER_CAP_SECONDS) if retry_after else backoff)
        result = client.create_job(name, command, phase=phase)
    _accepted(tracker, result, name, command)
    return result


def _accepted(tracker: Tracker, result: Result, name: str, command: str) -> bool:
    if result.status in (200, 201) and isinstance(result.body, dict) and result.body.get("uid"):
        tracker.accept(name, command, result.body["uid"])
        return True
    return False


def _retry_after(result: Result) -> float:
    try:
        return float(result.headers.get("retry-after", 0))
    except ValueError:
        return 0.0


def submit_many(
    client: ApiClient,
    tracker: Tracker,
    names: list[str],
    command: str,
    concurrency: int,
    attempts: int = 1,
) -> None:
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(lambda n: submit(client, tracker, n, command, attempts), names))


def resolve_unconfirmed(
    client: ApiClient, tracker: Tracker, command: str, attempts: int = 5
) -> None:
    """Ask again for names whose answer was lost. The retry is safe (D5)."""
    for name in sorted(tracker.unconfirmed()):
        submit(client, tracker, name, command, attempts=attempts, backoff=1.0)


# ---------------------------------------------------------------------- duplicate probe
def duplicate_probe(
    client: ApiClient, tracker: Tracker, name: str, command: str, concurrency: int
) -> list[Check]:
    """Same name and same command sent at once: one 201, the rest 200, one uid (D5)."""
    barrier = threading.Barrier(concurrency)

    def post(_: int) -> Result:
        barrier.wait(timeout=10)
        return client.create_job(name, command, phase="probe")

    tracker.attempt(name)
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(post, range(concurrency)))
    for r in results:
        _accepted(tracker, r, name, command)
    statuses = sorted(r.status for r in results)
    uids = {r.body.get("uid") for r in results if isinstance(r.body, dict) and r.body.get("uid")}
    conflict = client.create_job(name, command + " && echo different", phase="probe")
    invalid = client.create_job("Not_A_Valid-Name", command, phase="probe")
    return [
        Check(
            "duplicate_one_201_rest_200",
            statuses.count(201) == 1 and statuses.count(200) == concurrency - 1,
            f"{concurrency} concurrent requests gave {_tally(statuses)}",
        ),
        Check("duplicate_same_uid", len(uids) == 1, f"{len(uids)} uid(s) in the answers"),
        Check("different_command_gives_409", conflict.status == 409, f"status {conflict.status}"),
        Check("invalid_name_gives_400", invalid.status == 400, f"status {invalid.status}"),
    ]


def _tally(statuses: list[int]) -> dict[int, int]:
    return {s: statuses.count(s) for s in sorted(set(statuses))}


# ---------------------------------------------------------------------- steady load
class SteadyLoad:
    """Background traffic for chaos runs.

    New unique names at `rate` per second. Every `retry_every`-th request repeats an
    accepted name with the same command. A health probe runs next to it.
    """

    def __init__(
        self,
        client: ApiClient,
        tracker: Tracker,
        prefix: str,
        command: str,
        rate: float = 2.0,
        retry_every: int = 4,
        health_interval: float = 0.5,
        workers: int = 8,
        attempts: int = 30,
        rng: random.Random | None = None,
    ) -> None:
        self.client, self.tracker = client, tracker
        self.prefix, self.command = prefix, command
        self.period = 1.0 / rate
        self.retry_every = retry_every
        self.health_interval = health_interval
        self.attempts = attempts
        self.rng = rng or random.Random()
        self._stop = threading.Event()
        self._pool = ThreadPoolExecutor(max_workers=workers)
        self._threads: list[threading.Thread] = []
        self._count = 0

    def start(self) -> None:
        for target in (self._submitter, self._prober):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=30)
        self._pool.shutdown(wait=True)

    def wait_for_accepted(self, count: int, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(self.tracker.accepted()) >= count:
                return True
            time.sleep(0.05)
        return False

    def _submitter(self) -> None:
        while not self._stop.is_set():
            self._count += 1
            known = sorted(self.tracker.accepted())
            if self._count % self.retry_every == 0 and known:
                name = self.rng.choice(known)
                self._pool.submit(self._retry, name)
            else:
                name = f"{self.prefix}{self._count:05d}"
                self._pool.submit(
                    submit,
                    self.client,
                    self.tracker,
                    name,
                    self.command,
                    self.attempts,
                    1.0,
                    self._stop,
                )
            self._stop.wait(self.period)

    def _retry(self, name: str) -> None:
        result = self.client.create_job(name, self.command, phase="retry")
        _accepted(self.tracker, result, name, self.command)

    def _prober(self) -> None:
        while not self._stop.is_set():
            self.client.health()
            self._stop.wait(self.health_interval)


# ---------------------------------------------------------------------- waiting and cleanup
@dataclass
class Completion:
    done: bool
    pending: int
    seconds: float


def wait_for_completion(
    kube: KubeLike,
    tracker: Tracker,
    timeout: float,
    poll: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Completion:
    """Poll Kubernetes until every accepted job is Completed or Failed."""
    started = clock()
    pending = len(tracker.accepted())
    while True:
        try:
            states = {j["metadata"]["name"]: job_state(j) for j in kube.list_jobs()}
            pending = sum(1 for n in tracker.accepted() if states.get(n) not in FINISHED)
        except KubeError:
            pass  # Keep the last count. The API server can still be coming back.
        elapsed = clock() - started
        if pending == 0 or elapsed >= timeout:
            return Completion(pending == 0, pending, elapsed)
        sleep(poll)


def cleanup(client: ApiClient, names: list[str], concurrency: int) -> int:
    """Delete jobs through the API. Returns the number of failures."""
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(lambda n: client.delete_job(n), names))
    return sum(1 for r in results if r.status not in (204, 404))
