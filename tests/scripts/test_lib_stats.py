import pytest
from lib.stats import latency_summary, percentile, slo_verdict


def test_percentile_uses_nearest_rank():
    data = list(range(1, 101))
    assert percentile(data, 50) == 50
    assert percentile(data, 95) == 95
    assert percentile(data, 99) == 99
    assert percentile(data, 100) == 100


def test_percentile_of_small_samples():
    assert percentile([5], 99) == 5
    assert percentile([3, 1, 2], 50) == 2
    assert percentile([1, 2, 3, 4], 75) == 3


def test_percentile_of_nothing_is_none():
    assert percentile([], 50) is None


def test_percentile_rejects_bad_rank():
    with pytest.raises(ValueError):
        percentile([1], 0)
    with pytest.raises(ValueError):
        percentile([1], 101)


def test_slo_met_at_exactly_the_target():
    samples = [("/jobs", 201, 0.1)] * 99 + [("/jobs", 201, 0.9)]
    verdict = slo_verdict(samples)
    assert verdict["requests"] == 100
    assert verdict["under_threshold"] == 99
    assert verdict["ratio"] == 0.99
    assert verdict["met"] is True


def test_slo_missed_below_the_target():
    samples = [("/jobs", 201, 0.1)] * 98 + [("/jobs", 200, 0.6)] * 2
    assert slo_verdict(samples)["met"] is False


def test_slo_threshold_is_strictly_below_half_a_second():
    assert slo_verdict([("/jobs", 200, 0.5)])["under_threshold"] == 0


def test_slo_ignores_health_metrics_and_requests_without_an_answer():
    samples = [
        ("/health", 200, 9.0),
        ("/metrics", 200, 9.0),
        ("/health?x=1", 200, 9.0),
        ("/jobs", 0, 30.0),
        ("/jobs", 201, 0.05),
    ]
    verdict = slo_verdict(samples)
    assert verdict["requests"] == 1
    assert verdict["met"] is True


def test_slo_has_no_verdict_without_data():
    verdict = slo_verdict([("/health", 200, 0.1)])
    assert verdict["requests"] == 0
    assert verdict["ratio"] is None
    assert verdict["met"] is None


def test_latency_summary_in_milliseconds():
    summary = latency_summary([0.01 * i for i in range(1, 101)])
    assert summary == {
        "count": 100,
        "p50_ms": 500.0,
        "p95_ms": 950.0,
        "p99_ms": 990.0,
        "max_ms": 1000.0,
    }
    assert latency_summary([])["p50_ms"] is None
