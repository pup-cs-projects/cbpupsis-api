"""Percentile math behind the dashboard load test (tests/load, #155)."""

from __future__ import annotations

import pytest

from tests.load.stats import percentile, summarize


def test_percentile_nearest_rank_on_one_to_hundred():
    samples = list(range(1, 101))
    assert percentile(samples, 50) == 50
    assert percentile(samples, 90) == 90
    assert percentile(samples, 95) == 95
    assert percentile(samples, 100) == 100


def test_percentile_picks_an_observed_value_on_small_samples():
    # ceil(0.9 * 4) = 4th value; never an interpolated 37.
    assert percentile([40, 10, 30, 20], 90) == 40
    assert percentile([5.0], 95) == 5.0


@pytest.mark.parametrize("p", [0, -1, 101])
def test_percentile_rejects_out_of_range(p):
    with pytest.raises(ValueError):
        percentile([1, 2, 3], p)


def test_percentile_rejects_empty():
    with pytest.raises(ValueError):
        percentile([], 90)


def test_summarize_passes_when_targets_met():
    summary = summarize(
        [100.0] * 95 + [900.0] * 5,
        ["200"] * 100,
        wall_seconds=1.0,
        p90_target_ms=500,
        p95_target_ms=1000,
    )
    assert summary.p90_ms == 100
    assert summary.p95_ms == 100
    assert summary.passed


def test_summarize_fails_on_slow_p90_and_on_errors():
    summary = summarize(
        [100.0] * 80 + [600.0] * 20,
        ["200"] * 99 + ["500"],
        wall_seconds=1.0,
        p90_target_ms=500,
        p95_target_ms=1000,
    )
    assert summary.p90_ms == 600
    assert not summary.passed
    assert any("p90" in f for f in summary.failures)
    assert any("1 of 100 requests failed" in f for f in summary.failures)
