"""Latency statistics for the load tests.

Pure functions with no I/O, so the percentile math can be unit tested on its
own (tests/core/test_load_stats.py) while the load scripts stay out of pytest.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field


def percentile(samples: Sequence[float], p: float) -> float:
    """Return the ``p``-th percentile by the nearest-rank method.

    Nearest rank picks a value that was actually observed: the p90 is the
    smallest latency that at least 90% of requests were at or under. That is
    the reading SRS 4.1 targets ("90% of requests within 500ms"), and it never
    reports an interpolated value no request took.
    """
    if not samples:
        raise ValueError("percentile of an empty sample")
    if not 0 < p <= 100:
        raise ValueError("p must be in (0, 100]")
    ordered = sorted(samples)
    rank = math.ceil(p / 100 * len(ordered))
    return ordered[rank - 1]


@dataclass(frozen=True)
class Summary:
    """One run's results, in milliseconds."""

    requests: int
    ok: int
    statuses: dict[str, int]
    wall_seconds: float
    min_ms: float
    mean_ms: float
    p50_ms: float
    p90_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    p90_target_ms: float
    p95_target_ms: float
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.failures


def summarize(
    latencies_ms: Sequence[float],
    statuses: Sequence[str],
    *,
    wall_seconds: float,
    p90_target_ms: float,
    p95_target_ms: float,
) -> Summary:
    """Summarize a run and judge it against the targets.

    Latencies count every request, failed ones included: a request that came
    back 500 in 20ms must not pull the percentiles down. Any non-200 response
    also fails the run, because a fast error is not a met target.
    """
    if len(latencies_ms) != len(statuses):
        raise ValueError("one status per latency")
    counts = Counter(statuses)
    ok = counts.get("200", 0)
    p90 = percentile(latencies_ms, 90)
    p95 = percentile(latencies_ms, 95)
    failures: list[str] = []
    if p90 > p90_target_ms:
        failures.append(f"p90 {p90:.0f}ms is over the {p90_target_ms:.0f}ms target")
    if p95 > p95_target_ms:
        failures.append(f"p95 {p95:.0f}ms is over the {p95_target_ms:.0f}ms target")
    if ok != len(statuses):
        failures.append(f"{len(statuses) - ok} of {len(statuses)} requests failed")
    return Summary(
        requests=len(latencies_ms),
        ok=ok,
        statuses=dict(sorted(counts.items())),
        wall_seconds=wall_seconds,
        min_ms=min(latencies_ms),
        mean_ms=sum(latencies_ms) / len(latencies_ms),
        p50_ms=percentile(latencies_ms, 50),
        p90_ms=p90,
        p95_ms=p95,
        p99_ms=percentile(latencies_ms, 99),
        max_ms=max(latencies_ms),
        p90_target_ms=p90_target_ms,
        p95_target_ms=p95_target_ms,
        failures=failures,
    )


def render(summary: Summary) -> str:
    """Format a summary as the plain-text report the script prints."""
    lines = [
        f"requests   {summary.requests} ({summary.ok} OK)",
        f"statuses   {', '.join(f'{k}: {v}' for k, v in summary.statuses.items())}",
        f"wall time  {summary.wall_seconds:.2f}s",
        f"min        {summary.min_ms:.0f}ms",
        f"mean       {summary.mean_ms:.0f}ms",
        f"p50        {summary.p50_ms:.0f}ms",
        f"p90        {summary.p90_ms:.0f}ms (target <= {summary.p90_target_ms:.0f})",
        f"p95        {summary.p95_ms:.0f}ms (target <= {summary.p95_target_ms:.0f})",
        f"p99        {summary.p99_ms:.0f}ms",
        f"max        {summary.max_ms:.0f}ms",
        "",
        "PASS" if summary.passed else "FAIL",
        *(f"  - {failure}" for failure in summary.failures),
    ]
    return "\n".join(lines)
