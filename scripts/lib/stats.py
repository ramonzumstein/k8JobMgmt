"""Percentiles and the latency SLO (D12). Standard library only."""

import math
from collections.abc import Iterable

SLO_THRESHOLD_SECONDS = 0.5
SLO_TARGET = 0.99
# Probe and scrape traffic is left out, like in the Prometheus rule.
EXCLUDED_PATHS = ("/health", "/metrics")


def percentile(values: Iterable[float], pct: float) -> float | None:
    """Nearest-rank percentile. Returns None for no data."""
    data = sorted(values)
    if not data:
        return None
    if not 0 < pct <= 100:
        raise ValueError(f"percentile must be in (0, 100], got {pct}")
    rank = math.ceil(pct / 100 * len(data))
    return data[rank - 1]


def counts_as_slo_request(path: str, status: int) -> bool:
    """Status 0 means no HTTP answer, so there is no latency to judge."""
    return status != 0 and path.split("?")[0] not in EXCLUDED_PATHS


def slo_verdict(
    samples: Iterable[tuple[str, int, float]],
    threshold: float = SLO_THRESHOLD_SECONDS,
    target: float = SLO_TARGET,
) -> dict:
    """samples are (path, status, seconds). met is None when there is no data."""
    seconds = [s for path, status, s in samples if counts_as_slo_request(path, status)]
    total = len(seconds)
    under = sum(1 for s in seconds if s < threshold)
    ratio = under / total if total else None
    return {
        "requests": total,
        "under_threshold": under,
        "threshold_seconds": threshold,
        "ratio": ratio,
        "target": target,
        "met": None if ratio is None else ratio >= target,
    }


def latency_summary(seconds: Iterable[float]) -> dict:
    data = list(seconds)
    return {
        "count": len(data),
        "p50_ms": _ms(percentile(data, 50)),
        "p95_ms": _ms(percentile(data, 95)),
        "p99_ms": _ms(percentile(data, 99)),
        "max_ms": _ms(max(data) if data else None),
    }


def _ms(value: float | None) -> float | None:
    return None if value is None else round(value * 1000, 2)
