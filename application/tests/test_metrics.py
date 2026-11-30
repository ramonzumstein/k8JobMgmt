from jobapi.metrics import LATENCY_BUCKETS, Metrics


def test_all_documented_series_are_registered():
    text = Metrics().render().decode()
    for name in (
        "jobs_submitted_total",
        "jobs_completed_total",
        "jobs_failed_total",
        "s3_upload_errors_total",
        "k8s_api_reachable",
    ):
        assert f"# TYPE {name}" in text, name


def test_labelled_counters_count_events():
    metrics = Metrics()
    metrics.submission_errors.labels("k8s_unavailable").inc()
    metrics.submission_rejected.labels("conflict").inc(2)
    text = metrics.render().decode()
    assert 'job_submission_errors_total{reason="k8s_unavailable"} 1.0' in text
    assert 'job_submission_rejected_total{reason="conflict"} 2.0' in text


def test_latency_buckets_include_the_slo_threshold():
    # The 500 ms SLO ratio is exact only if a bucket boundary is at 0.5 s (D12).
    assert 0.5 in LATENCY_BUCKETS


def test_reachability_gauge_follows_the_callback():
    state = {"up": True}
    metrics = Metrics(k8s_reachable=lambda: state["up"])
    assert "k8s_api_reachable 1.0" in metrics.render().decode()
    state["up"] = False
    assert "k8s_api_reachable 0.0" in metrics.render().decode()


def test_each_instance_has_its_own_registry():
    first, second = Metrics(), Metrics()
    first.jobs_submitted.inc()
    assert "jobs_submitted_total 0.0" in second.render().decode()


def test_error_and_rejection_series_exist_at_zero_before_any_event():
    text = Metrics().render().decode()
    for reason in ("k8s_unavailable", "internal"):
        assert f'job_submission_errors_total{{reason="{reason}"}} 0.0' in text
    for reason in ("invalid", "conflict", "quota"):
        assert f'job_submission_rejected_total{{reason="{reason}"}} 0.0' in text
