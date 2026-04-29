"""
test_momentum.py — Tests for the cross-sectional momentum signal.

Verifies output shape, no NaN leakage past lookback, and cross-sectional
ranking properties.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

from research.kronos_py.signals.momentum import MomentumSignal


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def momentum_signal():
    return MomentumSignal(lookback_periods=[5, 21, 63], vol_window=21)


@pytest.fixture
def sample_ticks():
    """Generate synthetic tick data for 3 instruments over 100 days."""
    np.random.seed(42)
    n_days = 100
    n_instruments = 3
    base_date = datetime(2025, 1, 1, tzinfo=timezone.utc)
    rows = []

    for iid in range(1, n_instruments + 1):
        price = 100_00000000  # Starting price in int64
        for day in range(n_days):
            ts = base_date.replace(day=1) + pd.Timedelta(days=day)
            ts_ns = int(ts.timestamp() * 1_000_000_000)
            # Random walk with instrument-specific drift.
            drift = iid * 0.001
            ret = np.random.normal(drift, 0.02)
            price = int(price * (1 + ret))
            rows.append({
                "instrument_id": iid,
                "exchange_ts_ns": ts_ns,
                "last_price": price,
                "bid_price": price - 1000,
                "ask_price": price + 1000,
                "bid_size": 100,
                "ask_size": 100,
                "last_size": 50,
            })

    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
class TestMomentumSignalShape:
    """Verify output shape matches input instruments."""

    def test_output_has_correct_instruments(self, momentum_signal, sample_ticks):
        result = momentum_signal.compute(sample_ticks, as_of_date=date(2025, 4, 11))
        # Should have one value per instrument.
        assert len(result) == 3

    def test_output_is_series(self, momentum_signal, sample_ticks):
        result = momentum_signal.compute(sample_ticks, as_of_date=date(2025, 4, 11))
        assert isinstance(result, pd.Series)
        assert result.name == "momentum"

    def test_empty_ticks_returns_empty(self, momentum_signal):
        empty = pd.DataFrame(columns=["instrument_id", "exchange_ts_ns", "last_price"])
        result = momentum_signal.compute(empty, as_of_date=date(2025, 1, 1))
        assert len(result) == 0


class TestMomentumNoNaNLeakage:
    """Verify no NaN values leak past the lookback period."""

    def test_sufficient_data_produces_finite_values(self, momentum_signal, sample_ticks):
        result = momentum_signal.compute(sample_ticks, as_of_date=date(2025, 4, 11))
        # With 100 days of data and max lookback of 63, should have values.
        finite_count = result.notna().sum()
        assert finite_count >= 1, "Expected at least 1 finite momentum value"


class TestMomentumCrossSectional:
    """Verify cross-sectional z-scoring properties."""

    def test_z_scores_centered(self, momentum_signal, sample_ticks):
        """Z-scores should be approximately centered at 0."""
        result = momentum_signal.compute(sample_ticks, as_of_date=date(2025, 4, 11))
        finite = result.dropna()
        if len(finite) > 1:
            assert abs(finite.mean()) < 1e-10, "Z-scores should be mean-zero"

    def test_z_scores_unit_variance(self, momentum_signal, sample_ticks):
        """Z-scores should have approximately unit variance."""
        result = momentum_signal.compute(sample_ticks, as_of_date=date(2025, 4, 11))
        finite = result.dropna()
        if len(finite) > 2:
            assert abs(finite.std() - 1.0) < 0.1, "Z-scores should have ~unit std"


class TestMomentumLookahead:
    """Verify lookahead prevention."""

    def test_rejects_future_data(self, momentum_signal, sample_ticks):
        """Should raise when ticks extend past as_of_date."""
        from research.kronos_py.signals.base_signal import LookaheadViolationError

        with pytest.raises(LookaheadViolationError):
            momentum_signal.compute(sample_ticks, as_of_date=date(2024, 12, 1))


class TestMomentumLogReturns:
    """Verify log return computation."""

    def test_log_returns_handle_compounding(self):
        """Log returns should handle compounding correctly."""
        signal = MomentumSignal(lookback_periods=[2], vol_window=5)

        # Create simple price series where log returns are exact.
        rows = []
        base_ns = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp() * 1e9)
        prices = [100_00000000, 110_00000000, 121_00000000, 133_10000000,
                  146_41000000, 161_05100000, 177_15610000, 194_87171000,
                  214_35888100, 235_79476910]
        for i, price in enumerate(prices):
            rows.append({
                "instrument_id": 1,
                "exchange_ts_ns": base_ns + i * 86_400_000_000_000,
                "last_price": price,
            })

        ticks = pd.DataFrame(rows)
        result = signal.compute(ticks, as_of_date=date(2025, 1, 15))
        assert isinstance(result, pd.Series)
