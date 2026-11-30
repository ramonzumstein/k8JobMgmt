"""Invariants of a stress or chaos run. Pure functions over snapshots, plus one retry loop."""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from lib.api import Result
from lib.artifacts import ArtifactError, ArtifactSource
from lib.kube import KubeError, KubeLike, job_state
from lib.tracker import Tracker

ARTIFACT_FIELDS = ("name", "uid", "status", "command", "startTime", "completionTime")
FINISHED = ("Completed", "Failed")

# Statuses allowed per request phase outside fault windows (D20).
ALLOWED = {
    "load": {200, 201},
    "retry": {200},  # a retry of an accepted name never creates, so never 201 or 409
    "poll": {200},
    "health": {200},
}
# Added inside a fault window. Status 0 is a connection error. 500 and 409 stay forbidden.
FAULT_EXTRA = {0, 502, 503, 504}
CHECKED_PHASES = tuple(ALLOWED)


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    level: str = "error"  # a failed "warn" check is reported but does not fail the run


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if not c.ok and c.level == "error"]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if not c.ok and c.level == "warn"]

    @property
    def ok(self) -> bool:
        return not self.failed

    def extend(self, checks: list[Check]) -> None:
        self.checks.extend(checks)


@dataclass(frozen=True)
class FaultWindow:
    start: float
    end: float
    label: str
    tolerate_http_errors: bool = True


@dataclass(frozen=True)
class Counts:
    completed: float = 0.0
    failed: float = 0.0
    s3_errors: float = 0.0


def _sample(items, limit=5) -> str:
    items = sorted(items)
    more = f" (+{len(items) - limit} more)" if len(items) > limit else ""
    return ", ".join(map(str, items[:limit])) + more


# ---------------------------------------------------------------------- jobs
def check_jobs(tracker: Tracker, jobs: list[dict], prefix: str) -> list[Check]:
    by_name: dict[str, list[dict]] = {}
    for job in jobs:
        by_name.setdefault(job["metadata"]["name"], []).append(job)
    accepted = tracker.accepted()

    wrong_count = {n for n in accepted if len(by_name.get(n, [])) != 1}
    uid_mismatch = {
        n
        for n, acc in accepted.items()
        if n not in wrong_count and {by_name[n][0]["metadata"]["uid"]} != acc.uids
    }
    several_uids = {n for n, acc in accepted.items() if len(acc.uids) != 1}
    all_uids = [j["metadata"]["uid"] for n in accepted for j in by_name.get(n, [])]
    unknown = {n for n in by_name if n.startswith(prefix) and n not in tracker.attempted()}
    return [
        Check(
            "job_per_name",
            not wrong_count and len(all_uids) == len(set(all_uids)),
            f"names without exactly one Job: {_sample(wrong_count)}" if wrong_count else "",
        ),
        Check(
            "uid_matches_api",
            not uid_mismatch and not several_uids,
            f"Job uid differs from API answer: {_sample(uid_mismatch)}; "
            f"names with several uids in answers: {_sample(several_uids)}"
            if uid_mismatch or several_uids
            else "",
        ),
        Check(
            "no_unknown_jobs",
            not unknown,
            f"Jobs this run never sent: {_sample(unknown)}" if unknown else "",
        ),
    ]


def check_finished(tracker: Tracker, jobs: list[dict]) -> Check:
    state = {j["metadata"]["name"]: job_state(j) for j in jobs}
    accepted = tracker.accepted()
    pending = {n for n in accepted if state.get(n) not in FINISHED}
    return Check(
        "all_finished",
        not pending,
        f"{len(pending)} of {len(accepted)} not finished: {_sample(pending)}" if pending else "",
    )


# ---------------------------------------------------------------------- artifacts
def check_artifacts(
    tracker: Tracker,
    jobs: list[dict],
    keys: list[str],
    artifacts: ArtifactSource,
    prefix: str,
) -> list[Check]:
    by_name = {j["metadata"]["name"]: j for j in jobs}
    accepted = tracker.accepted()
    keys_by_name: dict[str, list[str]] = {}
    for key in keys:
        keys_by_name.setdefault(key.split("/", 1)[0], []).append(key)

    missing, extra, bad = [], [], []
    for name, acc in accepted.items():
        job = by_name.get(name)
        if job is None or job_state(job) not in FINISHED:
            continue
        uid = job["metadata"]["uid"]
        expected = f"{name}/{uid}/result.json"
        found = keys_by_name.get(name, [])
        if expected not in found:
            missing.append(name)
            continue
        if found != [expected]:
            extra.append(name)
        problem = _content_problem(artifacts.get_json(expected), name, uid, acc.command, job)
        if problem:
            bad.append(f"{name}: {problem}")

    orphans = {n for n in keys_by_name if n.startswith(prefix) and n not in tracker.attempted()}
    return [
        Check(
            "artifact_present",
            not missing,
            f"no artifact at <name>/<uid>/result.json for: {_sample(missing)}" if missing else "",
        ),
        Check(
            "artifact_exactly_one",
            not extra,
            f"several artifacts under one name: {_sample(extra)}" if extra else "",
        ),
        Check(
            "artifact_content",
            not bad,
            _sample(bad, limit=3) if bad else "",
        ),
        Check(
            "no_orphan_artifacts",
            not orphans,
            f"artifacts for jobs this run never sent: {_sample(orphans)}" if orphans else "",
        ),
    ]


def _content_problem(doc: dict, name: str, uid: str, command: str, job: dict) -> str:
    absent = [f for f in ARTIFACT_FIELDS if f not in doc]
    if absent:
        return f"missing fields {absent}"
    state = job_state(job)
    if doc["status"] != state:
        return f"status {doc['status']!r} but the Job is {state!r}"
    if (doc["name"], doc["uid"], doc["command"]) != (name, uid, command):
        return "name, uid or command differ from the Job"
    if state == "Completed" and not doc["completionTime"]:
        return "Completed without completionTime"
    return ""


# ---------------------------------------------------------------------- counters
_COUNTER = re.compile(r"^(jobs_completed_total|jobs_failed_total|s3_upload_errors_total)\s+(\S+)$")


def parse_counts(text: str) -> Counts:
    values = {}
    for line in text.splitlines():
        match = _COUNTER.match(line)
        if match:
            values[match.group(1)] = float(match.group(2))
    return Counts(
        values.get("jobs_completed_total", 0.0),
        values.get("jobs_failed_total", 0.0),
        values.get("s3_upload_errors_total", 0.0),
    )


def read_counts(kube: KubeLike) -> dict[str, Counts]:
    """Counters per API pod. A pod that cannot be read is left out."""
    counts = {}
    try:
        pods = kube.api_pods()
    except KubeError:
        return counts
    for pod in pods:
        try:
            counts[pod.name] = parse_counts(kube.pod_metrics(pod.name))
        except KubeError:
            continue
    return counts


def counted_delta(before: dict[str, Counts], after: dict[str, Counts]) -> tuple[float, float]:
    """Finished jobs counted since `before`, and S3 upload errors since `before`.

    A pod missing in `before` started later, so its counters start at zero.
    A counter below its old value means a container restart, so it also starts at zero.
    Pods that vanished are not in `after`. Their counts are lost, which shows as a difference.
    """
    counted = errors = 0.0
    for pod, now in after.items():
        old = before.get(pod, Counts())
        if now.completed < old.completed or now.failed < old.failed:
            old = Counts()
        counted += (now.completed - old.completed) + (now.failed - old.failed)
        errors += max(now.s3_errors - old.s3_errors, 0.0)
    return counted, errors


def check_counters(
    finished: int, before: dict[str, Counts], after: dict[str, Counts]
) -> list[Check]:
    """A crash between a write and a counter increment can lose one count (D4, D10).

    So the run asserts counted <= finished. Only counted > finished fails: it means a
    double count. The difference is reported. Killed pods also lose their counts.
    """
    counted, _ = counted_delta(before, after)
    lost = finished - counted
    return [
        Check(
            "counters_not_above_finished",
            counted <= finished,
            f"counted {counted:.0f}, finished {finished}, difference {lost:.0f}",
        ),
        Check(
            "counters_exact",
            counted == finished,
            f"counted {counted:.0f} of {finished} finished jobs"
            + (
                f", {lost:.0f} not counted (a crash or a replaced pod can lose counts)"
                if lost
                else ""
            ),
            level="warn",
        ),
    ]


# ---------------------------------------------------------------------- HTTP statuses
def in_window(result: Result, windows: list[FaultWindow], tolerant_only: bool = True) -> bool:
    end = result.started + result.seconds
    return any(
        result.started <= w.end and end >= w.start and (w.tolerate_http_errors or not tolerant_only)
        for w in windows
    )


def check_statuses(
    results: list[Result], windows: list[FaultWindow], strict_health: bool = False
) -> Check:
    violations: list[Result] = []
    tolerated = 0
    for r in results:
        if r.phase not in CHECKED_PHASES:
            continue
        allowed = ALLOWED[r.phase]
        if r.status in allowed:
            continue
        health_strict = r.phase == "health" and strict_health
        if not health_strict and r.status in FAULT_EXTRA and in_window(r, windows):
            tolerated += 1
            continue
        violations.append(r)
    if not violations:
        return Check("http_statuses", True, f"{tolerated} tolerated inside fault windows")
    counts: dict[str, int] = {}
    for r in violations:
        key = f"{r.phase} {r.method} {r.path.split('/')[1] if r.path != '/' else '/'}={r.status}"
        counts[key] = counts.get(key, 0) + 1
    first = violations[0]
    return Check(
        "http_statuses",
        False,
        f"{len(violations)} unexpected: {counts}; first: {first.method} {first.path} "
        f"-> {first.status} {first.error or ''}".strip(),
    )


def check_outage_behavior(results: list[Result], window: FaultWindow) -> list[Check]:
    """API server outage: POST /jobs answers 503 with Retry-After and /health stays 200."""
    inside = [r for r in results if in_window(r, [window], tolerant_only=False)]
    posts_503 = [r for r in inside if r.method == "POST" and r.status == 503]
    without_header = [r for r in posts_503 if not r.headers.get("retry-after")]
    health = [r for r in inside if r.phase == "health"]
    unhealthy = [r for r in health if r.status != 200]
    return [
        Check(
            "outage_503_with_retry_after",
            bool(posts_503) and not without_header,
            f"{len(posts_503)} answers 503, {len(without_header)} without Retry-After",
        ),
        Check(
            "outage_health_stayed_200",
            bool(health) and not unhealthy,
            f"{len(health)} health probes in the window, {len(unhealthy)} not 200",
        ),
    ]


# ---------------------------------------------------------------------- orchestration
def evaluate(
    tracker: Tracker,
    kube: KubeLike,
    artifacts: ArtifactSource,
    prefix: str,
    before: dict[str, Counts],
    results: list[Result],
    windows: list[FaultWindow],
    strict_health: bool = False,
) -> Report:
    jobs = kube.list_jobs()
    keys = artifacts.list_keys(prefix)
    report = Report()
    report.extend(check_jobs(tracker, jobs, prefix))
    finished = check_finished(tracker, jobs)
    report.checks.append(finished)
    report.extend(check_artifacts(tracker, jobs, keys, artifacts, prefix))
    state = {j["metadata"]["name"]: job_state(j) for j in jobs}
    done = sum(1 for n in tracker.accepted() if state.get(n) in FINISHED)
    report.extend(check_counters(done, before, read_counts(kube)))
    report.checks.append(check_statuses(results, windows, strict_health))
    return report


def verify_run(
    tracker: Tracker,
    kube: KubeLike,
    artifacts: ArtifactSource,
    prefix: str,
    before: dict[str, Counts],
    results: Callable[[], list[Result]],
    windows: list[FaultWindow],
    strict_health: bool = False,
    settle_timeout: float = 60.0,
    poll: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Report:
    """Evaluate until every check passes and the counters settle, or the time is up.

    Artifacts and counters arrive a little after a Job finishes, so one early look
    can fail on a healthy system. The last report is the verdict.
    """
    deadline = clock() + settle_timeout
    while True:
        try:
            report = evaluate(
                tracker, kube, artifacts, prefix, before, results(), windows, strict_health
            )
        except (KubeError, ArtifactError) as exc:
            report = Report([Check("sources_readable", False, str(exc))])
        settled = report.ok and not report.warnings
        if settled or clock() >= deadline:
            return report
        sleep(poll)
