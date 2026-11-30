import json
import threading
import time

from kubernetes.client.exceptions import ApiException

from jobapi.metrics import Metrics
from jobapi.watcher import CompletionWatcher
from jobcore.constants import ANN_CLAIMED_AT, ANN_CLAIMED_BY, ANN_UPLOADED
from jobcore.spec import build_job


def _count(counter):
    return counter._value.get()


def make_watcher(k8s, store, pod="pod-a", clock=time.time, claim_timeout=120.0):
    metrics = Metrics(k8s_reachable=lambda: k8s[0].reachable)
    return CompletionWatcher(
        k8s[0],
        store,
        metrics,
        pod_name=pod,
        claim_timeout=claim_timeout,
        resync_seconds=1,
        clock=clock,
    ), metrics


def new_job(k8s, defaults, name="j1", command="sleep 1"):
    client, batch, _ = k8s
    client.create_job(build_job(name, command, defaults))
    return client, batch


def test_completed_job_gets_an_artifact_and_is_counted_once(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1", succeeded=True)
    watcher, metrics = make_watcher(k8s, store)
    watcher.sync_once()
    job = client.get_job("j1")
    key = f"j1/{job.metadata.uid}/result.json"
    assert store.objects[key]["status"] == "Completed"
    assert store.objects[key]["name"] == "j1"
    assert store.objects[key]["completionTime"].endswith("Z")
    assert job.metadata.annotations[ANN_UPLOADED] == "true"
    assert _count(metrics.jobs_completed) == 1
    watcher.sync_once()  # A second pass finds nothing to do.
    assert _count(metrics.jobs_completed) == 1
    assert len(store.objects) == 1


def test_failed_job_gets_an_artifact_and_a_failed_count(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1", succeeded=False)
    watcher, metrics = make_watcher(k8s, store)
    watcher.sync_once()
    (payload,) = store.objects.values()
    assert payload["status"] == "Failed"
    assert payload["completionTime"] is not None
    assert _count(metrics.jobs_failed) == 1
    assert _count(metrics.jobs_completed) == 0


def test_running_job_is_left_alone(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.set_running("j1")
    watcher, metrics = make_watcher(k8s, store)
    watcher.sync_once()
    assert store.objects == {}
    assert ANN_CLAIMED_BY not in (client.get_job("j1").metadata.annotations or {})


def test_two_replicas_count_a_finished_job_exactly_once(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    a, ma = make_watcher(k8s, store, pod="pod-a")
    b, mb = make_watcher(k8s, store, pod="pod-b")
    stale = client.get_job("j1")  # Both replicas saw the same version of the Job.
    assert a.process(stale) is True
    assert b.process(stale) is False  # Its claim patch conflicts. The resourceVersion is old.
    assert _count(ma.jobs_completed) + _count(mb.jobs_completed) == 1
    assert store.puts == 1  # The claim guard stops the second replica from uploading.


def test_many_replicas_racing_count_exactly_once(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    watchers = [make_watcher(k8s, store, pod=f"pod-{i}") for i in range(8)]
    job = client.get_job("j1")
    threads = [threading.Thread(target=w.process, args=(job,)) for w, _ in watchers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(_count(m.jobs_completed) for _, m in watchers) == 1
    assert store.puts == 1


def test_a_fresh_claim_by_another_replica_is_respected(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    now = 1_000_000.0
    client.patch_annotations("j1", {ANN_CLAIMED_BY: "pod-b", ANN_CLAIMED_AT: str(now)})
    watcher, metrics = make_watcher(k8s, store, pod="pod-a", clock=lambda: now + 30)
    watcher.sync_once()
    assert store.objects == {}
    assert _count(metrics.jobs_completed) == 0


def test_a_stale_claim_is_taken_over_after_the_timeout(k8s, defaults, store):
    """The replica that claimed the Job crashed before it finalized."""
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    now = 1_000_000.0
    client.patch_annotations("j1", {ANN_CLAIMED_BY: "pod-b", ANN_CLAIMED_AT: str(now)})
    watcher, metrics = make_watcher(
        k8s, store, pod="pod-a", clock=lambda: now + 121, claim_timeout=120
    )
    watcher.sync_once()
    assert len(store.objects) == 1
    assert client.get_job("j1").metadata.annotations[ANN_UPLOADED] == "true"
    assert _count(metrics.jobs_completed) == 1


def test_upload_failure_keeps_the_job_unfinalized_and_a_retry_succeeds(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    watcher, metrics = make_watcher(k8s, store)
    ticks = [0.0]
    watcher.monotonic = lambda: ticks[0]
    store.fail = True
    watcher.sync_once()
    assert _count(metrics.s3_upload_errors) == 1
    assert _count(metrics.jobs_completed) == 0
    assert ANN_UPLOADED not in client.get_job("j1").metadata.annotations
    store.fail = False
    ticks[0] = 5.0  # Past the first backoff.
    watcher.sync_once()  # The owner retries on the next pass.
    assert len(store.objects) == 1
    assert _count(metrics.jobs_completed) == 1


def test_repeated_upload_after_a_crash_overwrites_the_same_object(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    first, _ = make_watcher(k8s, store, pod="pod-a")
    store.fail = True
    first.sync_once()  # pod-a claims. Then it "crashes" before it finalizes.
    store.fail = False
    now = time.time() + 1000
    second, metrics = make_watcher(k8s, store, pod="pod-b", clock=lambda: now)
    second.sync_once()
    assert len(store.objects) == 1  # Same key.
    assert _count(metrics.jobs_completed) == 1


def test_a_replica_that_loses_the_finalize_race_does_not_count(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    watcher, metrics = make_watcher(k8s, store)

    def other_replica_finalizes(name, uid):
        client.patch_annotations(name, {ANN_UPLOADED: "true"})

    store.before_put = other_replica_finalizes
    watcher.sync_once()
    assert _count(metrics.jobs_completed) == 0


def test_job_removed_by_ttl_during_processing_is_ignored(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    job = client.get_job("j1")
    batch.jobs.pop("j1")
    watcher, metrics = make_watcher(k8s, store)
    assert watcher.process(job) is False
    assert store.objects == {}


def test_watch_events_are_processed(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    watcher, metrics = make_watcher(k8s, store)
    _, version = client.list_jobs_with_version()
    batch.finish("j1")
    watcher.sync_once = lambda: version  # The list ran before the Job finished.
    watcher.run_cycle()
    assert _count(metrics.jobs_completed) == 1


def test_the_loop_survives_an_outage_and_catches_up(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    watcher, metrics = make_watcher(k8s, store)
    stop = threading.Event()
    batch.fail = ApiException(status=503, reason="down")
    thread = threading.Thread(target=watcher.run, args=(stop,), daemon=True)
    thread.start()
    try:
        deadline = time.time() + 5
        while time.time() < deadline and client.reachable:
            time.sleep(0.05)
        assert client.reachable is False
        assert thread.is_alive()  # An outage never kills the watcher.
        # The Job finishes while the API is down. Then the API comes back.
        batch.fail = None
        batch.finish("j1")
        deadline = time.time() + 8
        while time.time() < deadline and _count(metrics.jobs_completed) == 0:
            time.sleep(0.05)
        assert _count(metrics.jobs_completed) == 1
    finally:
        stop.set()
        thread.join(timeout=5)
    assert not thread.is_alive()


def test_artifact_content_matches_the_documented_shape(k8s, defaults, store):
    client, batch = new_job(k8s, defaults, command="echo hi")
    batch.set_running("j1")
    batch.finish("j1")
    watcher, _ = make_watcher(k8s, store)
    watcher.sync_once()
    (payload,) = store.objects.values()
    assert set(payload) == {"name", "uid", "status", "command", "startTime", "completionTime"}
    assert payload["command"] == "echo hi"
    json.dumps(payload)  # Must be JSON-safe.


def test_finalize_guard_closes_the_window_between_read_and_patch(k8s, defaults, store, monkeypatch):
    """Another replica finalizes after we read the Job and before we patch it."""
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    watcher, metrics = make_watcher(k8s, store)
    real_get = client.get_job
    state = {"interfered": False}

    def get_then_other_finalizes(name):
        current = real_get(name)
        if not state["interfered"] and (current.metadata.annotations or {}).get(ANN_CLAIMED_BY):
            state["interfered"] = True
            client.patch_annotations(
                name, {ANN_UPLOADED: "true"}
            )  # This changes the resourceVersion.
        return current

    monkeypatch.setattr(client, "get_job", get_then_other_finalizes)
    watcher.sync_once()
    assert state["interfered"] is True
    assert _count(metrics.jobs_completed) == 0  # The other replica owns the count.


def test_no_new_claim_after_stop_is_set(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    watcher, metrics = make_watcher(k8s, store)
    stop = threading.Event()
    stop.set()
    watcher.stop = stop
    assert watcher.process(client.get_job("j1")) is False
    assert ANN_CLAIMED_BY not in (client.get_job("j1").metadata.annotations or {})
    assert store.puts == 0


def test_run_leaves_the_watch_at_once_when_stop_is_set(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    watcher, _ = make_watcher(k8s, store)
    _, version = client.list_jobs_with_version()
    for i in range(50):
        client.create_job(build_job(f"w{i}", "sleep 1", defaults))
        batch.finish(f"w{i}")
    stop = threading.Event()
    seen = []
    real_process = watcher.process

    def process_then_stop(job):
        seen.append(job.metadata.name)
        stop.set()  # SIGTERM arrives while the watch is busy.
        return real_process(job)

    watcher.process = process_then_stop
    watcher.sync_once = lambda: version
    watcher.run(stop)
    assert len(seen) == 1  # No more events after stop.


def test_release_removes_only_own_unfinalized_claims(k8s, defaults, store):
    client, batch = new_job(k8s, defaults, name="mine")
    for name in ("done", "theirs"):
        client.create_job(build_job(name, "sleep 1", defaults))
    for name in ("mine", "done", "theirs"):
        batch.finish(name)
    client.patch_annotations("mine", {ANN_CLAIMED_BY: "pod-a", ANN_CLAIMED_AT: "1"})
    client.patch_annotations(
        "done", {ANN_CLAIMED_BY: "pod-a", ANN_CLAIMED_AT: "1", ANN_UPLOADED: "true"}
    )
    client.patch_annotations("theirs", {ANN_CLAIMED_BY: "pod-b", ANN_CLAIMED_AT: "1"})
    watcher, _ = make_watcher(k8s, store, pod="pod-a")
    assert watcher.release_claims() == 1
    assert ANN_CLAIMED_BY not in client.get_job("mine").metadata.annotations
    assert client.get_job("done").metadata.annotations[ANN_CLAIMED_BY] == "pod-a"
    assert client.get_job("theirs").metadata.annotations[ANN_CLAIMED_BY] == "pod-b"


def test_released_claim_is_taken_over_without_waiting_for_the_timeout(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    now = 1_000_000.0
    client.patch_annotations("j1", {ANN_CLAIMED_BY: "pod-a", ANN_CLAIMED_AT: str(now)})
    old, _ = make_watcher(k8s, store, pod="pod-a", clock=lambda: now)
    old.release_claims()
    new, metrics = make_watcher(k8s, store, pod="pod-b", clock=lambda: now + 1)
    new.sync_once()
    assert _count(metrics.jobs_completed) == 1


def test_run_releases_claims_on_exit(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    watcher, _ = make_watcher(k8s, store, pod="pod-a")
    client.patch_annotations("j1", {ANN_CLAIMED_BY: "pod-a", ANN_CLAIMED_AT: "1"})
    stop = threading.Event()
    stop.set()
    watcher.run(stop)
    assert ANN_CLAIMED_BY not in client.get_job("j1").metadata.annotations


def test_release_survives_an_outage(k8s, defaults, store):
    _, batch = new_job(k8s, defaults)
    watcher, _ = make_watcher(k8s, store)
    batch.fail = ApiException(status=503, reason="down")
    assert watcher.release_claims() == 0


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def test_own_claim_event_does_not_retry_a_failed_upload_at_once(k8s, defaults, store):
    """The claim patch makes a MODIFIED event. It must not start the next try."""
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    clock = Clock()
    watcher, metrics = make_watcher(k8s, store, clock=clock)
    watcher.monotonic = clock
    store.fail = True
    for _ in range(20):  # Twenty events in the same second, like a watch loop.
        watcher.process(client.get_job("j1"))
    assert _count(metrics.s3_upload_errors) == 1


def test_failed_upload_is_retried_after_the_backoff(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    clock = Clock()
    watcher, metrics = make_watcher(k8s, store, clock=clock)
    watcher.monotonic = clock
    store.fail = True
    watcher.process(client.get_job("j1"))
    clock.now += 0.5
    watcher.process(client.get_job("j1"))
    assert _count(metrics.s3_upload_errors) == 1
    clock.now += 1.0  # First backoff is 1 s.
    watcher.process(client.get_job("j1"))
    assert _count(metrics.s3_upload_errors) == 2
    store.fail = False
    clock.now += 2.0  # Second backoff is 2 s.
    assert watcher.process(client.get_job("j1")) is True
    assert _count(metrics.jobs_completed) == 1


def test_backoff_grows_to_a_cap(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    clock = Clock()
    watcher, metrics = make_watcher(k8s, store, clock=clock)
    watcher.monotonic = clock
    store.fail = True
    waits = []
    for _ in range(10):
        before = _count(metrics.s3_upload_errors)
        start = clock.now
        while _count(metrics.s3_upload_errors) == before:
            clock.now += 0.25
            watcher.process(client.get_job("j1"))
        waits.append(round(clock.now - start))
    assert waits[:5] == [0, 1, 2, 4, 8]
    assert max(waits) == 60


def test_other_jobs_are_not_held_back_by_one_failing_job(k8s, defaults, store):
    client, batch = new_job(k8s, defaults, name="a")
    client.create_job(build_job("b", "sleep 1", defaults))
    batch.finish("a")
    batch.finish("b")
    clock = Clock()
    watcher, metrics = make_watcher(k8s, store, clock=clock)
    watcher.monotonic = clock
    store.fail = True
    watcher.process(client.get_job("a"))
    store.fail = False
    assert watcher.process(client.get_job("b")) is True


def test_retry_state_is_dropped_for_jobs_that_are_gone(k8s, defaults, store):
    client, batch = new_job(k8s, defaults)
    batch.finish("j1")
    watcher, _ = make_watcher(k8s, store)
    store.fail = True
    watcher.sync_once()
    assert watcher.pending_retries() == 1
    client.delete_job("j1")
    watcher.sync_once()
    assert watcher.pending_retries() == 0
