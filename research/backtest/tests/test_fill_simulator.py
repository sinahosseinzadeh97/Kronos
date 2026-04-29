"""
test_fill_simulator.py -- Tests for the fill simulator.

Verifies:
  1. Fill at back of queue is delayed vs front of queue.
  2. Order cancelled when price moves away before fill.
  3. Transaction costs are nonzero for all fills.

These tests use a mock KronosBook to isolate fill logic from
the Cython build requirement, while still verifying the call
contract (estimate_queue_position is invoked, not bypassed).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np
import pytest

from research.backtest.event_bus import FillEvent, OrderEvent
from research.backtest.fill_simulator import BookSnapshot, FillSimulator
from research.backtest.transaction_costs import TransactionCostModel


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _make_book_snapshot(
    instrument_id: int = 1,
    best_bid: int = 100_00000000,
    best_ask: int = 101_00000000,
) -> BookSnapshot:
    """Create a simple BookSnapshot for testing."""
    return BookSnapshot(
        instrument_id=instrument_id,
        timestamp_ns=1_000_000_000,
        bid_prices=np.array([best_bid, best_bid - 1_00000000], dtype=np.int64),
        ask_prices=np.array([best_ask, best_ask + 1_00000000], dtype=np.int64),
        bid_sizes=np.array([100, 200], dtype=np.uint32),
        ask_sizes=np.array([100, 200], dtype=np.uint32),
        best_bid=best_bid,
        best_ask=best_ask,
    )


def _make_order(
    side: int = 0,
    price: int = 100_00000000,
    qty: int = 10_00000000,
    ts_ns: int = 1_000_000_000,
    order_id: int = 1,
) -> OrderEvent:
    return OrderEvent(
        timestamp_ns=ts_ns,
        instrument_id=1,
        side=side,
        price=price,
        qty=qty,
        order_type="LIMIT",
        order_id=order_id,
    )


def _make_mock_book(estimated_ahead: int, total_level_size: int) -> MagicMock:
    """Create a mock KronosBook that returns specific queue estimates."""
    mock = MagicMock()
    mock.estimate_queue_position.return_value = {
        "order_id": 0,
        "price": 100_00000000,
        "estimated_ahead": estimated_ahead,
        "total_level_size": total_level_size,
        "timestamp_ns": 1_000_000_000,
        "confidence_bps": 9000,
        "side": 0,
    }
    mock.get_bid_prices.return_value = np.array([100_00000000], dtype=np.int64)
    mock.get_ask_prices.return_value = np.array([101_00000000], dtype=np.int64)
    mock.get_bid_sizes.return_value = np.array([100], dtype=np.uint32)
    mock.get_ask_sizes.return_value = np.array([100], dtype=np.uint32)
    mock.best_bid.return_value = 100_00000000
    mock.best_ask.return_value = 101_00000000
    mock.spread_bps.return_value = 100  # 100 bps
    return mock


# ---------------------------------------------------------------------------
# Test: Back of queue is delayed vs front
# ---------------------------------------------------------------------------

class TestQueueDelays:
    """Verify fill delay increases with queue depth."""

    def test_back_of_queue_delayed_vs_front(self):
        """An order at the back of the queue should have a longer fill delay
        than one at the front, on average over many simulations."""
        snapshot = _make_book_snapshot()

        # Front of queue: 0 ahead out of 1000.
        front_book = _make_mock_book(estimated_ahead=0, total_level_size=1000)
        front_sim = FillSimulator(front_book, rng_seed=42)

        # Back of queue: 900 ahead out of 1000.
        back_book = _make_mock_book(estimated_ahead=900, total_level_size=1000)
        back_sim = FillSimulator(back_book, rng_seed=42)

        front_delays = []
        back_delays = []

        for i in range(100):
            order = _make_order(ts_ns=1_000_000_000 + i)

            front_fill = front_sim.simulate(order, snapshot)
            back_fill = back_sim.simulate(order, snapshot)

            if front_fill is not None:
                front_delays.append(front_fill.fill_ts_ns - order.timestamp_ns)
            if back_fill is not None:
                back_delays.append(back_fill.fill_ts_ns - order.timestamp_ns)

        # Back-of-queue fills should be delayed more on average.
        assert len(front_delays) > 0, "Front-of-queue should produce fills"
        assert len(back_delays) > 0, "Back-of-queue should produce fills"
        assert np.mean(back_delays) > np.mean(front_delays), (
            f"Back-of-queue mean delay ({np.mean(back_delays):.0f} ns) "
            f"should exceed front-of-queue ({np.mean(front_delays):.0f} ns)"
        )

    def test_estimate_queue_position_is_called(self):
        """Verify that the C++ bridge's estimate_queue_position is actually called."""
        mock_book = _make_mock_book(estimated_ahead=50, total_level_size=200)
        sim = FillSimulator(mock_book, rng_seed=42)
        snapshot = _make_book_snapshot()
        order = _make_order()

        sim.simulate(order, snapshot)

        # The C++ bridge method MUST have been called.
        mock_book.estimate_queue_position.assert_called_once_with(
            instrument_id=order.instrument_id,
            price=order.price,
            qty=order.qty,
            side=order.side,
            ts_ns=order.timestamp_ns,
        )


# ---------------------------------------------------------------------------
# Test: Order cancelled when price moves away
# ---------------------------------------------------------------------------

class TestPriceMoveAway:
    """Verify order is cancelled (returns None) when price moves away."""

    def test_buy_order_cancelled_when_no_bid_levels(self):
        """Buy limit order returns None if there are no bid levels."""
        mock_book = _make_mock_book(estimated_ahead=0, total_level_size=100)
        sim = FillSimulator(mock_book, rng_seed=42)

        # Snapshot with empty bid side.
        empty_snapshot = BookSnapshot(
            instrument_id=1,
            timestamp_ns=1_000_000_000,
            bid_prices=np.array([], dtype=np.int64),
            ask_prices=np.array([101_00000000], dtype=np.int64),
            bid_sizes=np.array([], dtype=np.uint32),
            ask_sizes=np.array([100], dtype=np.uint32),
            best_bid=0,
            best_ask=101_00000000,
        )

        order = _make_order(side=0, price=99_00000000)
        result = sim.simulate(order, empty_snapshot)
        assert result is None, "Buy order should be cancelled with no bid levels"

    def test_sell_order_cancelled_when_no_ask_levels(self):
        """Sell limit order returns None if there are no ask levels."""
        mock_book = _make_mock_book(estimated_ahead=0, total_level_size=100)
        sim = FillSimulator(mock_book, rng_seed=42)

        empty_snapshot = BookSnapshot(
            instrument_id=1,
            timestamp_ns=1_000_000_000,
            bid_prices=np.array([100_00000000], dtype=np.int64),
            ask_prices=np.array([], dtype=np.int64),
            bid_sizes=np.array([100], dtype=np.uint32),
            ask_sizes=np.array([], dtype=np.uint32),
            best_bid=100_00000000,
            best_ask=0,
        )

        order = _make_order(side=1, price=105_00000000)
        result = sim.simulate(order, empty_snapshot)
        assert result is None, "Sell order should be cancelled with no ask levels"

    def test_buy_order_fills_when_crossing_spread(self):
        """Buy order priced at or above best ask should fill."""
        mock_book = _make_mock_book(estimated_ahead=0, total_level_size=100)
        sim = FillSimulator(mock_book, rng_seed=42)
        snapshot = _make_book_snapshot()

        # Price at best_ask -- crosses the spread.
        order = _make_order(side=0, price=101_00000000)
        result = sim.simulate(order, snapshot)
        assert result is not None, "Buy order crossing spread should fill"


# ---------------------------------------------------------------------------
# Test: Transaction costs are nonzero
# ---------------------------------------------------------------------------

class TestTransactionCostsNonzero:
    """Verify that transaction costs are nonzero for all fills."""

    def test_costs_nonzero_for_buy_fill(self):
        """Transaction costs must be > 0 for a buy fill."""
        cost_model = TransactionCostModel()
        cost = cost_model.total_cost(
            venue="XNAS",
            side=0,
            qty=10_00000000,
            spread_bps=100,
            adv=1000_00000000,
        )
        assert cost > 0, f"Transaction cost should be > 0, got {cost}"

    def test_costs_nonzero_for_sell_fill(self):
        """Transaction costs must be > 0 for a sell fill."""
        cost_model = TransactionCostModel()
        cost = cost_model.total_cost(
            venue="XNAS",
            side=1,
            qty=10_00000000,
            spread_bps=100,
            adv=1000_00000000,
        )
        assert cost > 0, f"Transaction cost should be > 0, got {cost}"

    def test_all_four_components_contribute(self):
        """All four cost components should be independently nonzero."""
        cost_model = TransactionCostModel()

        fees = cost_model.exchange_fees("XNAS", 0, 10_00000000)
        spread = cost_model.bid_ask_spread_cost(100, 10_00000000)
        impact = cost_model.market_impact(10_00000000, 1000_00000000, 0)
        borrow = cost_model.borrow_cost(1, -10_00000000, 30)

        assert fees > 0, f"Exchange fees should be > 0, got {fees}"
        assert spread > 0, f"Spread cost should be > 0, got {spread}"
        assert impact > 0, f"Market impact should be > 0, got {impact}"
        assert borrow > 0, f"Borrow cost should be > 0, got {borrow}"

    def test_borrow_cost_zero_for_longs(self):
        """Borrow cost must be 0 for long positions."""
        cost_model = TransactionCostModel()
        cost = cost_model.borrow_cost(1, 10_00000000, 30)
        assert cost == 0, "Borrow cost should be 0 for long positions"
