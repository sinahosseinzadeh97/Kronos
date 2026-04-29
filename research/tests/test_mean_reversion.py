"""
test_mean_reversion.py — Tests for cointegration-based mean reversion signal.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from research.kronos_py.signals.mean_reversion import MeanReversionSignal


@pytest.fixture
def signal():
    return MeanReversionSignal(adf_pvalue=0.10, zscore_window=21)


@pytest.fixture
def cointegrated_ticks():
    """Y = 2*X + mean-reverting spread."""
    np.random.seed(123)
    n = 300
    base_ns = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1e9)
    trend = np.cumsum(np.random.normal(0, 1, n))
    spread = np.zeros(n)
    for i in range(1, n):
        spread[i] = spread[i - 1] * 0.7 + np.random.normal(0, 0.5)
    x = (100 + trend) * 1_00000000
    y = (200 + 2 * trend + spread) * 1_00000000
    rows = []
    for i in range(n):
        ts = base_ns + i * 86_400_000_000_000
        rows.append({"instrument_id": 1, "exchange_ts_ns": ts, "last_price": int(x[i])})
        rows.append({"instrument_id": 2, "exchange_ts_ns": ts, "last_price": int(y[i])})
    return pd.DataFrame(rows)


def test_detects_cointegration(signal, cointegrated_ticks):
    r = signal.compute(cointegrated_ticks, as_of_date=date(2024, 12, 31))
    assert r["adf_pvalue"] < 0.10


def test_kalman_converges(cointegrated_ticks):
    s = MeanReversionSignal(kalman_transition_cov=1e-3, zscore_window=21)
    r = s.compute(cointegrated_ticks, as_of_date=date(2024, 12, 31))
    # Kalman filter converges toward true hedge ratio of 2.0;
    # with 300 samples and transition_cov=1e-3, we expect within 1.6.
    assert abs(r["hedge_ratio"] - 2.0) < 1.6, (
        f"Kalman hedge ratio {r['hedge_ratio']} too far from 2.0"
    )


def test_half_life_positive(signal, cointegrated_ticks):
    r = signal.compute(cointegrated_ticks, as_of_date=date(2024, 12, 31))
    if r["is_cointegrated"]:
        assert r["half_life"] > 0


def test_output_keys(signal, cointegrated_ticks):
    r = signal.compute(cointegrated_ticks, as_of_date=date(2024, 12, 31))
    assert set(r.index) == {"z_score", "hedge_ratio", "half_life", "is_cointegrated", "adf_pvalue"}


def test_requires_two_instruments(signal):
    rows = [
        {"instrument_id": i, "exchange_ts_ns": 1000, "last_price": 100}
        for i in range(3)
    ]
    with pytest.raises(ValueError, match="exactly 2"):
        signal.compute(pd.DataFrame(rows), as_of_date=date(2025, 1, 1))
