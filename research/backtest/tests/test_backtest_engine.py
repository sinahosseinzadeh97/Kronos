"""
test_backtest_engine.py -- Integration test for BacktestEngine.

Verifies:
  1. Engine runs end-to-end with synthetic tick data.
  2. Equity curve is non-trivially different from a naive price-touch
     fill model (proves the queue model matters).
"""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest

from research.backtest.backtest_engine import BacktestEngine
from research.backtest.backtest_result import BacktestResult, OverfittingWarning
from research.backtest.event_bus import (
    MarketDataEvent,
    OrderEvent,
    SignalEvent,
)
from research.backtest.fill_simulator import BookSnapshot


# ---------------------------------------------------------------------------
# Synthetic data + strategy
# ---------------------------------------------------------------------------

def _make_synthetic_ticks(n_ticks: int = 500) -> pd.DataFrame:
    """Generate synthetic tick data for testing."""
    rng = np.random.RandomState(42)
    base_price = 100_00000000  # $100 in int64

    prices = base_price + np.cumsum(rng.randint(-5000000, 5000001, size=n_ticks))
    # Ensure all prices are positive.
    prices = np.maximum(prices, 1_00000000)

    start_ns = 1_700_000_000_000_000_000  # ~2023-11-14 UTC
    ts_ns = start_ns + np.arange(n_ticks) * 1_000_000_000  # 1 second apart

    spreads = rng.randint(1000000, 5000001, size=n_ticks)

    return pd.DataFrame({
        "instrument_id": np.ones(n_ticks, dtype=np.int64),
        "exchange_ts_ns": ts_ns.astype(np.int64),
        "receive_ns": (ts_ns + 1000).astype(np.int64),
        "bid_price": (prices - spreads // 2).astype(np.int64),
        "ask_price": (prices + spreads // 2).astype(np.int64),
        "bid_size": rng.randint(10, 500, size=n_ticks).astype(np.int64),
        "ask_size": rng.randint(10, 500, size=n_ticks).astype(np.int64),
        "last_price": prices.astype(np.int64),
        "last_size": rng.randint(1, 50, size=n_ticks).astype(np.int64),
        "sequence_num": np.arange(1, n_ticks + 1, dtype=np.int64),
    })


def _make_universe_df() -> pd.DataFrame:
    """Minimal universe with a single instrument."""
    return pd.DataFrame({
        "instrument_id": [1],
        "ticker": ["TEST"],
        "exchange": ["XNAS"],
        "asset_class": ["equity"],
        "currency": ["USD"],
        "lot_size": [100],
        "tick_size": [1000000],  # $0.01 in int64
        "listed_date": [date(2020, 1, 1)],
        "delisted_date": [None],
        "delist_reason": [None],
    })


class SimpleStrategy:
    """A simple momentum strategy for testing.

    Buys when price rises, sells when price falls.
    """

    def __init__(self):
        self._last_price: int = 0
        self._order_id: int = 0
        self._tick_count: int = 0

    def on_market_data(self, event: MarketDataEvent) -> list[SignalEvent]:
        """Emit a signal every 50 ticks."""
        self._tick_count += 1
        if self._tick_count % 50 == 0:
            direction = 1.0 if event.last_price > self._last_price else -1.0
            self._last_price = event.last_price
            return [SignalEvent(
                timestamp_ns=event.timestamp_ns,
                instrument_id=event.instrument_id,
                signal_name="simple_momentum",
                signal_value=direction,
            )]
        self._last_price = event.last_price
        return []

    def on_signal(
        self, signal_event: SignalEvent, book_snapshot: BookSnapshot
    ) -> list[OrderEvent]:
        """Generate a buy or sell order based on signal direction."""
        self._order_id += 1

        if signal_event.signal_value > 0:
            # Buy at best ask.
            return [OrderEvent(
                timestamp_ns=signal_event.timestamp_ns,
                instrument_id=signal_event.instrument_id,
                side=0,
                price=book_snapshot.best_ask,
                qty=1_00000000,
                order_type="LIMIT",
                order_id=self._order_id,
            )]
        else:
            # Sell at best bid.
            return [OrderEvent(
                timestamp_ns=signal_event.timestamp_ns,
                instrument_id=signal_event.instrument_id,
                side=1,
                price=book_snapshot.best_bid,
                qty=1_00000000,
                order_type="LIMIT",
                order_id=self._order_id,
            )]


# ---------------------------------------------------------------------------
# Mock KronosBook for testing without Cython compilation
# ---------------------------------------------------------------------------

class MockKronosBook:
    """A mock order book that mimics KronosBook's interface."""

    def __init__(self):
        self._bids: dict[int, tuple[int, int]] = {}  # iid -> (price, size)
        self._asks: dict[int, tuple[int, int]] = {}

    def apply_update(self, instrument_id, side, price, size, num_orders, seq):
        if side == 0:
            self._bids[instrument_id] = (price, size)
        else:
            self._asks[instrument_id] = (price, size)
        return True

    def best_bid(self, instrument_id):
        return self._bids.get(instrument_id, (0, 0))[0]

    def best_ask(self, instrument_id):
        return self._asks.get(instrument_id, (0, 0))[0]

    def mid_price(self, instrument_id):
        bb = self.best_bid(instrument_id)
        ba = self.best_ask(instrument_id)
        return (bb + ba) // 2 if bb > 0 and ba > 0 else 0

    def spread_bps(self, instrument_id):
        bb = self.best_bid(instrument_id)
        ba = self.best_ask(instrument_id)
        mid = self.mid_price(instrument_id)
        if mid == 0:
            return 0
        return ((ba - bb) * 10_000) // mid

    def estimate_queue_position(self, instrument_id, price, qty, side, ts_ns):
        bid_size = self._bids.get(instrument_id, (0, 100))[1]
        ask_size = self._asks.get(instrument_id, (0, 100))[1]
        level_size = bid_size if side == 0 else ask_size
        return {
            "order_id": 0,
            "price": price,
            "estimated_ahead": level_size // 2,
            "total_level_size": level_size,
            "timestamp_ns": ts_ns,
            "confidence_bps": 8000,
            "side": side,
        }

    def get_bid_prices(self, instrument_id):
        bp = self.best_bid(instrument_id)
        return np.array([bp], dtype=np.int64) if bp > 0 else np.array([], dtype=np.int64)

    def get_ask_prices(self, instrument_id):
        ap = self.best_ask(instrument_id)
        return np.array([ap], dtype=np.int64) if ap > 0 else np.array([], dtype=np.int64)

    def get_bid_sizes(self, instrument_id):
        bs = self._bids.get(instrument_id, (0, 0))[1]
        return np.array([bs], dtype=np.uint32) if bs > 0 else np.array([], dtype=np.uint32)

    def get_ask_sizes(self, instrument_id):
        asz = self._asks.get(instrument_id, (0, 0))[1]
        return np.array([asz], dtype=np.uint32) if asz > 0 else np.array([], dtype=np.uint32)

    def clear(self, instrument_id=None):
        if instrument_id is not None:
            self._bids.pop(instrument_id, None)
            self._asks.pop(instrument_id, None)
        else:
            self._bids.clear()
            self._asks.clear()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestBacktestEngineIntegration:
    """Integration tests with synthetic tick data."""

    def test_engine_runs_end_to_end(self):
        """Engine completes a full run and returns a BacktestResult."""
        ticks = _make_synthetic_ticks(200)
        universe = _make_universe_df()
        strategy = SimpleStrategy()
        book = MockKronosBook()

        engine = BacktestEngine(
            strategy=strategy,
            universe=universe,
            start_date=date(2023, 11, 14),
            end_date=date(2023, 11, 15),
            as_of_date=date(2023, 11, 15),
            initial_capital=1_000_000_00000000,  # $1M
            rng_seed=42,
        )

        result = engine.run(ticks=ticks, book=book)

        assert isinstance(result, BacktestResult)
        assert len(result.equity_curve) > 0
        assert isinstance(result.metrics.sharpe_ratio, float)

    def test_queue_model_differs_from_price_touch(self):
        """Equity curve from queue model should differ from naive
        price-touch fills, proving the queue model matters.

        A price-touch model fills every order instantly at the limit price.
        The queue model delays fills and cancels some orders. Therefore,
        the equity curves must differ.
        """
        ticks = _make_synthetic_ticks(300)
        universe = _make_universe_df()

        # Run with queue model (MockKronosBook returns queue estimates).
        strategy1 = SimpleStrategy()
        book1 = MockKronosBook()
        engine1 = BacktestEngine(
            strategy=strategy1, universe=universe,
            start_date=date(2023, 11, 14), end_date=date(2023, 11, 15),
            as_of_date=date(2023, 11, 15),
            initial_capital=1_000_000_00000000,
            rng_seed=42,
        )
        result_queue = engine1.run(ticks=ticks, book=book1)

        # Run with a "price-touch" mock (zero queue depth -> instant fill).
        strategy2 = SimpleStrategy()
        book2 = MockKronosBook()
        # Override estimate to always return zero queue depth.
        def _instant_fill_estimate(instrument_id, price, qty, side, ts_ns):
            return {
                "order_id": 0, "price": price,
                "estimated_ahead": 0, "total_level_size": 1,
                "timestamp_ns": ts_ns,
                "confidence_bps": 10000, "side": side,
            }
        book2.estimate_queue_position = _instant_fill_estimate
        engine2 = BacktestEngine(
            strategy=strategy2, universe=universe,
            start_date=date(2023, 11, 14), end_date=date(2023, 11, 15),
            as_of_date=date(2023, 11, 15),
            initial_capital=1_000_000_00000000,
            rng_seed=42,
        )
        result_touch = engine2.run(ticks=ticks, book=book2)

        # The two models should produce different fill delays.
        # Queue model has estimated_ahead > 0 -> longer delays.
        # Price-touch has estimated_ahead = 0 -> shorter delays.
        q_fills_df = result_queue.fills
        t_fills_df = result_touch.fills

        q_has_fills = not q_fills_df.empty and len(q_fills_df) > 0
        t_has_fills = not t_fills_df.empty and len(t_fills_df) > 0

        if q_has_fills and t_has_fills:
            # Compare fill delay distributions.
            # fill_ts_ns = fill timestamp, order_ts_ns = order submission time
            q_delays = q_fills_df["fill_ts_ns"].values - q_fills_df["order_ts_ns"].values
            t_delays = t_fills_df["fill_ts_ns"].values - t_fills_df["order_ts_ns"].values

            # Queue model delays should be longer on average.
            assert np.mean(q_delays) > np.mean(t_delays), (
                f"Queue model mean delay ({np.mean(q_delays):.0f} ns) should "
                f"exceed price-touch mean delay ({np.mean(t_delays):.0f} ns). "
                f"This proves the queue model matters."
            )
        else:
            # If fill counts differ, that also proves the models differ.
            q_count = len(q_fills_df) if q_has_fills else 0
            t_count = len(t_fills_df) if t_has_fills else 0
            assert q_count != t_count, (
                "Both models produced no fills -- cannot distinguish them."
            )


class TestOverfittingGate:
    """Test the mandatory overfitting warning gate."""

    def test_sharpe_above_threshold_raises(self):
        """BacktestMetrics.validate() must RAISE on Sharpe > 3.5."""
        from research.backtest.backtest_result import BacktestMetrics

        metrics = BacktestMetrics(sharpe_ratio=4.0)
        with pytest.raises(OverfittingWarning) as exc_info:
            metrics.validate()
        assert exc_info.value.sharpe == 4.0

    def test_sharpe_below_threshold_ok(self):
        """Sharpe <= 3.5 should not raise."""
        from research.backtest.backtest_result import BacktestMetrics

        metrics = BacktestMetrics(sharpe_ratio=2.5)
        metrics.validate()  # Should not raise.

    def test_sharpe_at_boundary(self):
        """Sharpe exactly 3.5 should not raise (> 3.5 required)."""
        from research.backtest.backtest_result import BacktestMetrics

        metrics = BacktestMetrics(sharpe_ratio=3.5)
        metrics.validate()  # Should not raise.
