import copy

from lib.api import Result
from lib.artifacts import ArtifactError
from lib.kube import KubeError, PodInfo
from lib.tracker import Tracker
from lib.verify import (
    Counts,
    FaultWindow,
    Report,
    check_artifacts,
    check_counters,
    check_finished,
    check_jobs,
    check_outage_behavior,
    check_statuses,
    counted_delta,
    parse_counts,
    verify_run,
)

PREFIX = "run1-"


def job(name, uid=None, state="Completed"):
    conds = []
    if state in ("Completed", "Failed"):
        conds = [{"type": "Complete" if state == "Completed" else "Failed", "status": "True"}]
    return {
        "metadata": {"name": name, "uid": uid or f"uid-{name}"},
        "status": {"conditions": conds},
    }


def doc(name, uid=None, status="Completed", command="sleep 1"):
    return {
        "name": name,
        "uid": uid or f"uid-{name}",
        "status": status,
        "command": command,
        "startTime": "2026-11-27T10:00:00Z",
        "completionTime": "2026-11-27T10:00:01Z" if status == "Completed" else None,
    }


class Store:
    def __init__(self, objects=None):
        self.objects = objects or {}

    def list_keys(self, prefix=""):
        return sorted(k for k in self.objects if k.startswith(prefix))

    def get_json(self, key):
        if key not in self.objects:
            raise ArtifactError("missing")
        return copy.deepcopy(self.objects[key])


def tracker_with(*names, command="sleep 1"):
    tracker = Tracker()
    for name in names:
        tracker.accept(name, command, f"uid-{name}")
    return tracker


def by_name(checks):
    return {c.name: c for c in checks}


def good_world(names=("run1-a", "run1-b")):
    jobs = [job(n) for n in names]
    store = Store({f"{n}/uid-{n}/result.json": doc(n) for n in names})
    return tracker_with(*names), jobs, store


# ---------------------------------------------------------------------- jobs
def test_a_correct_run_passes_every_job_and_artifact_check():
    tracker, jobs, store = good_world()
    checks = check_jobs(tracker, jobs, PREFIX)
    checks += [check_finished(tracker, jobs)]
    checks += check_artifacts(tracker, jobs, store.list_keys(PREFIX), store, PREFIX)
    assert all(c.ok for c in checks), [c for c in checks if not c.ok]


def test_two_jobs_with_one_name_fail():
    tracker, jobs, _ = good_world()
    jobs.append(job("run1-a", uid="another"))
    assert not by_name(check_jobs(tracker, jobs, PREFIX))["job_per_name"].ok


def test_a_name_without_a_job_fails():
    tracker, jobs, _ = good_world()
    assert not by_name(check_jobs(tracker, jobs[:1], PREFIX))["job_per_name"].ok


def test_job_uid_must_equal_the_uid_in_the_api_answers():
    tracker, jobs, _ = good_world()
    jobs[0]["metadata"]["uid"] = "someone-else"
    assert not by_name(check_jobs(tracker, jobs, PREFIX))["uid_matches_api"].ok


def test_api_answers_with_two_uids_for_one_name_fail():
    tracker, jobs, _ = good_world()
    tracker.accept("run1-a", "sleep 1", "a-second-uid")
    assert not by_name(check_jobs(tracker, jobs, PREFIX))["uid_matches_api"].ok


def test_a_job_with_the_run_prefix_that_was_never_sent_fails():
    tracker, jobs, _ = good_world()
    jobs.append(job("run1-ghost"))
    jobs.append(job("other-run-job"))
    checks = by_name(check_jobs(tracker, jobs, PREFIX))
    assert not checks["no_unknown_jobs"].ok
    assert "run1-ghost" in checks["no_unknown_jobs"].detail
    assert "other-run-job" not in checks["no_unknown_jobs"].detail


def test_a_job_that_was_sent_but_never_confirmed_is_not_unknown():
    tracker, jobs, _ = good_world()
    tracker.attempt("run1-lost-answer")
    jobs.append(job("run1-lost-answer"))
    assert by_name(check_jobs(tracker, jobs, PREFIX))["no_unknown_jobs"].ok


def test_unfinished_jobs_are_listed():
    tracker, jobs, _ = good_world()
    jobs[1] = job("run1-b", state="Running")
    check = check_finished(tracker, jobs)
    assert not check.ok
    assert "1 of 2 not finished" in check.detail


# ---------------------------------------------------------------------- artifacts
def run_artifacts(tracker, jobs, store):
    return by_name(check_artifacts(tracker, jobs, store.list_keys(PREFIX), store, PREFIX))


def test_a_finished_job_without_artifact_fails():
    tracker, jobs, store = good_world()
    del store.objects["run1-a/uid-run1-a/result.json"]
    assert not run_artifacts(tracker, jobs, store)["artifact_present"].ok


def test_an_unfinished_job_needs_no_artifact():
    tracker, jobs, store = good_world()
    jobs[0] = job("run1-a", state="Running")
    del store.objects["run1-a/uid-run1-a/result.json"]
    assert run_artifacts(tracker, jobs, store)["artifact_present"].ok


def test_a_second_artifact_under_the_same_name_fails():
    tracker, jobs, store = good_world()
    store.objects["run1-a/old-uid/result.json"] = doc("run1-a", uid="old-uid")
    assert not run_artifacts(tracker, jobs, store)["artifact_exactly_one"].ok


def test_artifact_prefix_match_does_not_confuse_run1_1_and_run1_10():
    tracker, jobs, store = good_world(("run1-1", "run1-10"))
    assert run_artifacts(tracker, jobs, store)["artifact_exactly_one"].ok


def test_artifact_status_must_match_the_job():
    tracker, jobs, store = good_world()
    store.objects["run1-a/uid-run1-a/result.json"]["status"] = "Failed"
    check = run_artifacts(tracker, jobs, store)["artifact_content"]
    assert not check.ok and "status 'Failed' but the Job is 'Completed'" in check.detail


def test_artifact_must_have_all_documented_fields():
    tracker, jobs, store = good_world()
    del store.objects["run1-a/uid-run1-a/result.json"]["startTime"]
    check = run_artifacts(tracker, jobs, store)["artifact_content"]
    assert not check.ok and "startTime" in check.detail


def test_artifact_command_must_match_the_accepted_command():
    tracker, jobs, store = good_world()
    store.objects["run1-a/uid-run1-a/result.json"]["command"] = "other"
    assert not run_artifacts(tracker, jobs, store)["artifact_content"].ok


def test_completed_artifact_needs_a_completion_time():
    tracker, jobs, store = good_world()
    store.objects["run1-a/uid-run1-a/result.json"]["completionTime"] = None
    assert not run_artifacts(tracker, jobs, store)["artifact_content"].ok


def test_failed_job_artifact_has_status_failed_and_no_completion_time():
    tracker = tracker_with("run1-f")
    jobs = [job("run1-f", state="Failed")]
    store = Store({"run1-f/uid-run1-f/result.json": doc("run1-f", status="Failed")})
    assert all(c.ok for c in check_artifacts(tracker, jobs, store.list_keys(), store, PREFIX))


def test_an_artifact_for_a_job_the_run_never_sent_is_an_orphan():
    tracker, jobs, store = good_world()
    store.objects["run1-ghost/u/result.json"] = doc("run1-ghost", uid="u")
    store.objects["other-run-x/u/result.json"] = doc("other-run-x", uid="u")
    check = run_artifacts(tracker, jobs, store)["no_orphan_artifacts"]
    assert not check.ok
    assert "run1-ghost" in check.detail and "other-run-x" not in check.detail


# ---------------------------------------------------------------------- counters
def counts(c=0, f=0, e=0):
    return Counts(float(c), float(f), float(e))


def test_parse_counts_reads_totals_and_ignores_created_series():
    text = (
        "jobs_completed_total 4.0\njobs_completed_created 1.7e+09\n"
        "jobs_failed_total 1.0\ns3_upload_errors_total 2.0\n"
        'job_submission_errors_total{reason="x"} 9.0\n'
    )
    assert parse_counts(text) == Counts(4.0, 1.0, 2.0)
    assert parse_counts("") == Counts()


def test_counted_delta_sums_over_pods_since_the_start():
    before = {"p1": counts(2, 1), "p2": counts(0, 0)}
    after = {"p1": counts(5, 1), "p2": counts(3, 2)}
    assert counted_delta(before, after) == (8.0, 0.0)


def test_a_pod_that_started_later_counts_from_zero():
    assert counted_delta({}, {"new": counts(4, 1)}) == (5.0, 0.0)


def test_a_restarted_container_counts_from_zero():
    assert counted_delta({"p": counts(10, 0)}, {"p": counts(2, 0)}) == (2.0, 0.0)


def test_a_vanished_pod_loses_its_counts():
    assert counted_delta({"gone": counts(3, 0)}, {}) == (0.0, 0.0)


def test_counted_equal_to_finished_passes_both_checks():
    checks = by_name(check_counters(10, {}, {"p": counts(7, 3)}))
    assert checks["counters_not_above_finished"].ok and checks["counters_exact"].ok


def test_a_lost_count_is_a_warning_and_not_a_failure():
    report = Report(check_counters(10, {}, {"p": counts(8, 1)}))
    assert report.ok
    assert [c.name for c in report.warnings] == ["counters_exact"]
    assert "1 not counted" in report.warnings[0].detail


def test_counting_more_than_finished_fails():
    report = Report(check_counters(10, {}, {"p": counts(8, 3)}))
    assert [c.name for c in report.failed] == ["counters_not_above_finished"]
    assert "difference -1" in report.failed[0].detail


# ---------------------------------------------------------------------- statuses
def res(status, phase="load", method="POST", path="/jobs", started=100.0, seconds=0.05, **kw):
    return Result(method, path, status, seconds, started, phase=phase, **kw)


WINDOW = FaultWindow(start=110.0, end=120.0, label="fault")


def test_only_200_and_201_are_allowed_for_load_outside_windows():
    ok = [res(201), res(200), res(200, "retry"), res(200, "poll", "GET", "/jobs/a")]
    assert check_statuses(ok, []).ok
    for bad in (500, 503, 409, 400, 0, 404):
        assert not check_statuses([res(bad)], []).ok, bad


def test_a_retry_never_answers_201_or_409():
    assert not check_statuses([res(201, "retry")], []).ok
    assert not check_statuses([res(409, "retry")], [WINDOW]).ok


def test_502_503_504_and_connection_errors_pass_inside_a_window_only():
    inside = [res(s, started=112.0) for s in (502, 503, 504, 0)]
    assert check_statuses(inside, [WINDOW]).ok
    assert not check_statuses([res(503, started=130.0)], [WINDOW]).ok


def test_500_and_409_fail_even_inside_a_window():
    assert not check_statuses([res(500, started=112.0)], [WINDOW]).ok
    assert not check_statuses([res(409, started=112.0)], [WINDOW]).ok


def test_a_request_that_overlaps_the_window_edge_counts_as_inside():
    assert check_statuses([res(503, started=108.0, seconds=3.0)], [WINDOW]).ok


def test_a_window_that_tolerates_nothing_allows_nothing():
    strict = FaultWindow(110.0, 120.0, "s3", tolerate_http_errors=False)
    assert not check_statuses([res(503, started=112.0)], [strict]).ok


def test_probe_and_cleanup_requests_are_not_judged_here():
    assert check_statuses([res(409, "probe"), res(400, "probe"), res(404, "cleanup")], []).ok


def test_health_may_fail_in_a_window_unless_strict():
    probe = [res(503, "health", "GET", "/health", started=112.0)]
    assert check_statuses(probe, [WINDOW]).ok
    assert not check_statuses(probe, [WINDOW], strict_health=True).ok


def test_status_failure_detail_names_phase_status_and_first_request():
    check = check_statuses([res(500, error=None)], [])
    assert "load POST jobs=500" in check.detail and "POST /jobs -> 500" in check.detail


def test_outage_checks_need_503_with_retry_after_and_healthy_probes():
    inside = [
        res(503, started=112.0, headers={"retry-after": "5"}),
        res(200, "health", "GET", "/health", started=113.0),
    ]
    assert all(c.ok for c in check_outage_behavior(inside, WINDOW))


def test_outage_without_a_503_fails():
    inside = [res(201, started=112.0), res(200, "health", "GET", "/health", started=113.0)]
    checks = by_name(check_outage_behavior(inside, WINDOW))
    assert not checks["outage_503_with_retry_after"].ok


def test_outage_503_without_retry_after_fails():
    inside = [res(503, started=112.0), res(200, "health", "GET", "/health", started=113.0)]
    assert not by_name(check_outage_behavior(inside, WINDOW))["outage_503_with_retry_after"].ok


def test_outage_with_an_unhealthy_probe_or_no_probe_fails():
    bad = [
        res(503, started=112.0, headers={"retry-after": "5"}),
        res(503, "health", "GET", "/health", started=113.0),
    ]
    assert not by_name(check_outage_behavior(bad, WINDOW))["outage_health_stayed_200"].ok
    none = [res(503, started=112.0, headers={"retry-after": "5"})]
    assert not by_name(check_outage_behavior(none, WINDOW))["outage_health_stayed_200"].ok


# ---------------------------------------------------------------------- verify_run
class StubKube:
    def __init__(self, jobs, metrics="jobs_completed_total 2.0\n", fail_first=0):
        self.jobs = jobs
        self.metrics = metrics
        self.fail_first = fail_first
        self.list_calls = 0

    def list_jobs(self):
        self.list_calls += 1
        if self.list_calls <= self.fail_first:
            raise KubeError("refused")
        return self.jobs

    def api_pods(self):
        return [PodInfo("p1", True, False)]

    def pod_metrics(self, pod):
        return self.metrics


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def run_verify(tracker, kube, store, clock, **kw):
    return verify_run(
        tracker,
        kube,
        store,
        PREFIX,
        {},
        lambda: [],
        [],
        settle_timeout=20,
        poll=2,
        sleep=clock.sleep,
        clock=clock,
        **kw,
    )


def test_verify_run_waits_until_the_artifacts_arrive():
    tracker, jobs, full = good_world()
    store = Store()
    clock = Clock()
    real_list = store.list_keys

    def list_keys(prefix=""):
        if clock.now >= 4:  # artifacts show up after two polls
            store.objects.update(full.objects)
        return real_list(prefix)

    store.list_keys = list_keys
    report = run_verify(tracker, StubKube(jobs), store, clock)
    assert report.ok and clock.now == 4


def test_verify_run_returns_the_failing_report_when_time_is_up():
    tracker, jobs, _ = good_world()
    clock = Clock()
    report = run_verify(tracker, StubKube(jobs), Store(), clock)
    assert not report.ok
    assert "artifact_present" in [c.name for c in report.failed]
    assert clock.now >= 20


def test_verify_run_keeps_polling_while_a_warning_remains_then_returns_ok():
    tracker, jobs, store = good_world()
    clock = Clock()
    report = run_verify(tracker, StubKube(jobs, metrics="jobs_completed_total 1.0\n"), store, clock)
    assert report.ok and report.warnings and clock.now >= 20


def test_verify_run_survives_kubectl_errors_and_reports_them():
    tracker, jobs, store = good_world()
    clock = Clock()
    report = run_verify(
        tracker, StubKube(jobs, "jobs_completed_total 2.0\n", fail_first=2), store, clock
    )
    assert report.ok and clock.now == 4
    stuck = run_verify(tracker, StubKube(jobs, fail_first=999), store, Clock())
    assert [c.name for c in stuck.failed] == ["sources_readable"]
