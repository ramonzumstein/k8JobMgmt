"""Prometheus metrics (D10). Each app instance has its own registry. Tests stay isolated."""

from collections.abc import Callable

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

LATENCY_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5)
CONTENT_TYPE = CONTENT_TYPE_LATEST
SUBMISSION_ERROR_REASONS = ("k8s_unavailable", "internal")
SUBMISSION_REJECTED_REASONS = ("invalid", "conflict", "quota")
AUTH_FAILURE_REASONS = ("missing", "invalid", "forbidden", "unavailable")


class Metrics:
    def __init__(self, k8s_reachable: Callable[[], bool] | None = None) -> None:
        self.registry = CollectorRegistry()
        self.jobs_submitted = Counter(
            "jobs_submitted_total", "Jobs created by this replica.", registry=self.registry
        )
        self.jobs_completed = Counter(
            "jobs_completed_total",
            "Jobs that completed, counted once by the replica that finalized the artifact.",
            registry=self.registry,
        )
        self.jobs_failed = Counter(
            "jobs_failed_total",
            "Jobs that failed, counted once by the replica that finalized the artifact.",
            registry=self.registry,
        )
        self.submission_errors = Counter(
            "job_submission_errors_total",
            "POST /jobs requests that failed on the platform side.",
            ["reason"],
            registry=self.registry,
        )
        self.submission_rejected = Counter(
            "job_submission_rejected_total",
            "POST /jobs requests rejected because of a client problem.",
            ["reason"],
            registry=self.registry,
        )
        # Create the known label values at 0. Without this a series appears only after
        # the first event, and rate() and alerts see nothing before it.
        for reason in SUBMISSION_ERROR_REASONS:
            self.submission_errors.labels(reason)
        for reason in SUBMISSION_REJECTED_REASONS:
            self.submission_rejected.labels(reason)
        # Kept apart from the submission counters, so failed logins never fire an alert.
        self.auth_failures = Counter(
            "auth_failures_total",
            "Requests rejected by authentication or authorization.",
            ["reason"],
            registry=self.registry,
        )
        for reason in AUTH_FAILURE_REASONS:
            self.auth_failures.labels(reason)
        self.s3_upload_errors = Counter(
            "s3_upload_errors_total", "Failed artifact uploads.", registry=self.registry
        )
        self.request_duration = Histogram(
            "http_request_duration_seconds",
            "HTTP request duration.",
            ["method", "route", "status"],
            buckets=LATENCY_BUCKETS,
            registry=self.registry,
        )
        self.k8s_api_reachable = Gauge(
            "k8s_api_reachable",
            "1 when the last Kubernetes API call succeeded, 0 when it failed.",
            registry=self.registry,
        )
        if k8s_reachable is not None:
            self.k8s_api_reachable.set_function(lambda: 1.0 if k8s_reachable() else 0.0)
        else:
            self.k8s_api_reachable.set(1)

    def render(self) -> bytes:
        return generate_latest(self.registry)
