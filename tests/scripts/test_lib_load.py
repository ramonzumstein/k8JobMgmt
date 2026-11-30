import threading

from harness import running_sim
from lib.api import ApiClient, Result
from lib.kube import KubeError
from lib.load import (
    SteadyLoad,
    cleanup,
    duplicate_probe,
    resolve_unconfirmed,
    submit,
    submit_many,
    wait_for_completion,
)
from lib.tracker import Tracker
from lib.verify import check_statuses


class ScriptedClient:
    """Answers from a list, one per call. Records the phases."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.phases = []

    def create_job(self, name, command, phase="load"):
        self.phases.append(phase)
        status, body, headers = self.answers.pop(0)
        return Result("POST", "/jobs", status, 0.01, 0.0, phase, body, headers, job=name)


def test_submit_records_the_uid_of_a_201():
    tracker = Tracker()
    client = ScriptedClient([(201, {"uid": "u1"}, {})])
    submit(client, tracker, "a", "x")
    assert tracker.accepted()["a"].uids == {"u1"}


def test_submit_retries_the_same_name_after_a_503_and_waits_for_retry_after():
    tracker = Tracker()
    client = ScriptedClient([(503, None, {"retry-after": "5"}), (201, {"uid": "u1"}, {})])
    waits = []
    submit(client, tracker, "a", "x", attempts=3, sleep=waits.append)
    assert waits == [2.0]  # Retry-After 5 is capped at 2 seconds
    assert tracker.accepted()["a"].uids == {"u1"}
    assert tracker.unconfirmed() == set()


def test_submit_without_attempts_left_leaves_the_name_unconfirmed():
    tracker = Tracker()
    client = ScriptedClient([(0, None, {})])
    submit(client, tracker, "a", "x", attempts=1)
    assert tracker.unconfirmed() == {"a"}
    assert tracker.accepted() == {}


def test_submit_stops_retrying_when_asked():
    stop = threading.Event()
    stop.set()
    client = ScriptedClient([(503, None, {}), (201, {"uid": "u"}, {})])
    submit(client, Tracker(), "a", "x", attempts=5, stop=stop)
    assert len(client.phases) == 1


def test_duplicate_probe_passes_against_the_real_api():
    with running_sim() as sim:
        client, tracker = ApiClient(sim.base_url, host=None), Tracker()
        checks = duplicate_probe(client, tracker, "dup-1", "sleep 1", concurrency=12)
        assert all(c.ok for c in checks), checks
        assert set(tracker.accepted()) == {"dup-1"}
        assert len(sim.kube.list_jobs()) == 1
        assert {r.phase for r in client.snapshot()} == {"probe"}


def test_duplicate_probe_notices_two_creations():
    answers = [(201, {"uid": "u1"}, {}), (201, {"uid": "u2"}, {})] + [
        (409, None, {}),
        (400, None, {}),
    ]
    client = ScriptedClient(answers)
    checks = {c.name: c for c in duplicate_probe(client, Tracker(), "d", "x", concurrency=2)}
    assert not checks["duplicate_one_201_rest_200"].ok
    assert not checks["duplicate_same_uid"].ok
    assert checks["different_command_gives_409"].ok and checks["invalid_name_gives_400"].ok


def test_submit_many_creates_every_job_once():
    with running_sim() as sim:
        client, tracker = ApiClient(sim.base_url, host=None), Tracker()
        names = [f"m-{i}" for i in range(30)]
        submit_many(client, tracker, names, "echo hi", concurrency=10)
        assert set(tracker.accepted()) == set(names)
        assert len(sim.kube.list_jobs()) == 30
        assert check_statuses(client.snapshot(), []).ok


def test_steady_load_mixes_new_names_retries_and_health_probes():
    with running_sim() as sim:
        client, tracker = ApiClient(sim.base_url, host=None), Tracker()
        load = SteadyLoad(
            client, tracker, "s-", "echo hi", rate=40, retry_every=3, health_interval=0.1
        )
        load.start()
        assert load.wait_for_accepted(8, timeout=10)
        load.stop()
        phases = {r.phase for r in client.snapshot()}
        assert {"load", "retry", "health"} <= phases
        assert check_statuses(client.snapshot(), []).ok
        assert tracker.unconfirmed() == set()
        assert len(sim.kube.list_jobs()) == len(tracker.accepted())


def test_resolve_unconfirmed_asks_again_and_gets_200_for_an_existing_job():
    with running_sim() as sim:
        client, tracker = ApiClient(sim.base_url, host=None), Tracker()
        client.create_job("lost", "echo hi")  # the answer is "lost": the tracker never saw it
        tracker.attempt("lost")
        resolve_unconfirmed(client, tracker, "echo hi")
        assert tracker.unconfirmed() == set()
        assert client.snapshot()[-1].status == 200


def test_wait_for_completion_polls_until_every_job_is_finished():
    with running_sim(job_seconds=0.3) as sim:
        client, tracker = ApiClient(sim.base_url, host=None), Tracker()
        submit_many(client, tracker, [f"w-{i}" for i in range(5)], "echo hi", 5)
        done = wait_for_completion(sim.kube, tracker, timeout=20, poll=0.1)
        assert done.done and done.pending == 0


def test_wait_for_completion_times_out_and_reports_pending():
    class Stuck:
        def list_jobs(self):
            raise KubeError("refused")

    tracker = Tracker()
    tracker.accept("a", "x", "u")
    now = [0.0]
    result = wait_for_completion(
        Stuck(),
        tracker,
        timeout=10,
        poll=2,
        sleep=lambda s: now.__setitem__(0, now[0] + s),
        clock=lambda: now[0],
    )
    assert not result.done and result.pending == 1 and result.seconds >= 10


def test_cleanup_deletes_through_the_api():
    with running_sim() as sim:
        client, tracker = ApiClient(sim.base_url, host=None), Tracker()
        submit_many(client, tracker, ["c-1", "c-2"], "echo hi", 2)
        assert cleanup(client, ["c-1", "c-2"], 2) == 0
        assert sim.kube.list_jobs() == []
        assert cleanup(client, ["c-1"], 1) == 0  # 404 counts as gone
