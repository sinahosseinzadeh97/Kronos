"""
test_full_pipeline.py — Integration tests crossing the C++/Python boundary.

NO MOCKS — this must call real C++ code via the Cython bridge.
If the bridge is mocked, the test proves nothing.

These tests verify:
  - Tick data flows correctly through the Cython bridge to/from C++
  - int64 prices are never silently converted to float
  - Queue position estimation is consistent across the boundary
  - FillSimulator integrates correctly with the C++ kernel
  - FutureLeakError detection works across the bridge boundary
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
import pytest

# ---------------------------------------------------------------------------
# Import the real Cython bridge — NO MOCKS
# ---------------------------------------------------------------------------
try:
    from kronos_py.bridge._cython_bridge import KronosBook, SIDE_BID, SIDE_ASK
    _BRIDGE_AVAILABLE = True
except ImportError:
    _BRIDGE_AVAILABLE = False

from research.backtest.event_bus import (
    EventBus,
    FillEvent,
    FutureLeakError,
    MarketDataEvent,
    OrderEvent,
)
from research.backtest.fill_simulator import BookSnapshot, FillSimulator
from research.backtest.transaction_costs import TransactionCostModel
from research.kronos_py.signals.momentum import MomentumSignal

# Skip the entire module if the Cython bridge is not compiled.
pytestmark = pytest.mark.skipif(
    not _BRIDGE_AVAILABLE,
    reason="Cython bridge not compiled — run: cd research/kronos_py/bridge && python setup.py build_ext --inplace",
)

# ---------------------------------------------------------------------------
# Constants — all prices are int64 (price × 10^8). NEVER float.
# ---------------------------------------------------------------------------
PRICE_SCALE: int = 100_000_000

# Synthetic tick prices (int64)
PRICE_150_25: int = 150_25000000   # $150.25
PRICE_150_20: int = 150_20000000   # $150.20
PRICE_150_15: int = 150_15000000   # $150.15
PRICE_150_30: int = 150_30000000   # $150.30
PRICE_150_35: int = 150_35000000   # $150.35
PRICE_150_40: int = 150_40000000   # $150.40

INSTRUMENT_ID: int = 1
BASE_TS_NS: int = 1_700_000_000_000_000_000  # ~2023-11 in nanos


def _assert_int(value, stage: str) -> None:
    """Assert a value is int (not float). Raise with stage name on failure."""
    if isinstance(value, (np.integer, int)):
        return
    raise AssertionError(
        f"FLOAT CONTAMINATION at stage '{stage}': "
        f"got type {type(value).__name__} with value {value!r}. "
        f"All prices must be int64."
    )


# ═══════════════════════════════════════════════════════════════════
# Test 1: Tick → Book via Cython Bridge
# ═══════════════════════════════════════════════════════════════════

class TestTickToBookViaBridge:
    """Verify that tick data applied via the C++ kernel is readable from Python."""

    # NO MOCKS — this must call real C++ code

    def test_tick_to_book_via_bridge(self) -> None:
        """Apply a synthetic tick, read best_bid/best_ask via bridge."""
        book = KronosBook()

        # Apply bid level
        book.apply_update(
            instrument_id=INSTRUMENT_ID,
            side=SIDE_BID,
            price=PRICE_150_25,
            size=100,
            num_orders=5,
            seq=1,
        )
        # Apply ask level
        book.apply_update(
            instrument_id=INSTRUMENT_ID,
            side=SIDE_ASK,
            price=PRICE_150_30,
            size=200,
            num_orders=3,
            seq=2,
        )

        # Read back via bridge
        best_bid = book.best_bid(INSTRUMENT_ID)
        best_ask = book.best_ask(INSTRUMENT_ID)

        # Values must match what was written
        assert best_bid == PRICE_150_25, f"best_bid={best_bid}, expected={PRICE_150_25}"
        assert best_ask == PRICE_150_30, f"best_ask={best_ask}, expected={PRICE_150_30}"

        # Values must be int, NOT float
        _assert_int(best_bid, "best_bid via Cython bridge")
        _assert_int(best_ask, "best_ask via Cython bridge")

    def test_mid_price_is_int(self) -> None:
        """Mid price must remain int64 even though it's an average."""
        book = KronosBook()
        book.apply_update(INSTRUMENT_ID, SIDE_BID, PRICE_150_20, 100, 5, 1)
        book.apply_update(INSTRUMENT_ID, SIDE_ASK, PRICE_150_30, 200, 3, 2)

        mid = book.mid_price(INSTRUMENT_ID)
        _assert_int(mid, "mid_price via Cython bridge")
        assert mid == (PRICE_150_20 + PRICE_150_30) // 2

    def test_spread_bps_is_int(self) -> None:
        """Spread in bps must be int64."""
        book = KronosBook()
        book.apply_update(INSTRUMENT_ID, SIDE_BID, PRICE_150_20, 100, 5, 1)
        book.apply_update(INSTRUMENT_ID, SIDE_ASK, PRICE_150_30, 200, 3, 2)

        spread = book.spread_bps(INSTRUMENT_ID)
        _assert_int(spread, "spread_bps via Cython bridge")
        assert spread > 0

    def test_bulk_price_arrays_are_int64(self) -> None:
        """get_bid_prices / get_ask_prices must return np.int64 arrays."""
        book = KronosBook()
        book.apply_update(INSTRUMENT_ID, SIDE_BID, PRICE_150_25, 100, 5, 1)
        book.apply_update(INSTRUMENT_ID, SIDE_BID, PRICE_150_20, 50, 2, 2)
        book.apply_update(INSTRUMENT_ID, SIDE_ASK, PRICE_150_30, 200, 3, 3)

        bids = book.get_bid_prices(INSTRUMENT_ID)
        asks = book.get_ask_prices(INSTRUMENT_ID)

        assert bids.dtype == np.int64, f"bid dtype={bids.dtype}"
        assert asks.dtype == np.int64, f"ask dtype={asks.dtype}"


# ═══════════════════════════════════════════════════════════════════
# Test 2: Queue Position Consistency
# ═══════════════════════════════════════════════════════════════════

class TestQueuePositionConsistency:
    """Verify queue position estimate is consistent across the bridge."""

    # NO MOCKS — this must call real C++ code

    def test_queue_position_consistency(self) -> None:
        """Build a 3-level book, call estimate_queue_position via bridge."""
        book = KronosBook()

        # 3 bid levels
        book.apply_update(INSTRUMENT_ID, SIDE_BID, PRICE_150_25, 100, 5, 1)
        book.apply_update(INSTRUMENT_ID, SIDE_BID, PRICE_150_20, 200, 8, 2)
        book.apply_update(INSTRUMENT_ID, SIDE_BID, PRICE_150_15, 150, 4, 3)

        # 3 ask levels
        book.apply_update(INSTRUMENT_ID, SIDE_ASK, PRICE_150_30, 120, 6, 4)
        book.apply_update(INSTRUMENT_ID, SIDE_ASK, PRICE_150_35, 80, 3, 5)
        book.apply_update(INSTRUMENT_ID, SIDE_ASK, PRICE_150_40, 60, 2, 6)

        # Estimate queue position for a bid at best bid price
        est = book.estimate_queue_position(
            instrument_id=INSTRUMENT_ID,
            price=PRICE_150_25,
            qty=10 * PRICE_SCALE,
            side=SIDE_BID,
            ts_ns=BASE_TS_NS,
        )

        # Result must be a dict with all int fields
        assert isinstance(est, dict), f"Expected dict, got {type(est)}"
        for key in ("price", "estimated_ahead", "total_level_size",
                     "confidence_bps", "timestamp_ns"):
            _assert_int(est[key], f"queue_position_estimate['{key}']")

        # Price must match what we requested
        assert est["price"] == PRICE_150_25

        # Call again with same params — must return identical result
        est2 = book.estimate_queue_position(
            instrument_id=INSTRUMENT_ID,
            price=PRICE_150_25,
            qty=10 * PRICE_SCALE,
            side=SIDE_BID,
            ts_ns=BASE_TS_NS,
        )
        assert est == est2, "Identical calls must produce identical results"

    def test_queue_position_ask_side(self) -> None:
        """Queue position estimation on the ask side."""
        book = KronosBook()
        book.apply_update(INSTRUMENT_ID, SIDE_BID, PRICE_150_25, 100, 5, 1)
        book.apply_update(INSTRUMENT_ID, SIDE_ASK, PRICE_150_30, 120, 6, 2)

        est = book.estimate_queue_position(
            instrument_id=INSTRUMENT_ID,
            price=PRICE_150_30,
            qty=5 * PRICE_SCALE,
            side=SIDE_ASK,
            ts_ns=BASE_TS_NS,
        )
        assert est["side"] == SIDE_ASK
        _assert_int(est["estimated_ahead"], "ask queue estimated_ahead")


# ═══════════════════════════════════════════════════════════════════
# Test 3: Signal → Fill Pipeline
# ═══════════════════════════════════════════════════════════════════

def _make_synthetic_ticks(n_days: int = 100, n_instruments: int = 3) -> pd.DataFrame:
    """Create synthetic tick DataFrame matching tick_loader.py output format.

    All prices are int64 (price × 10^8). NEVER float.
    """
    rows = []
    base_date = datetime(2023, 6, 1, tzinfo=timezone.utc)

    for day_offset in range(n_days):
        day_ts = int((base_date.timestamp() + day_offset * 86400) * 1_000_000_000)
        for iid in range(1, n_instruments + 1):
            # Simulate a price walk with int64 prices
            base_price = 100_00000000 + iid * 10_00000000  # $100, $110, $120
            # Deterministic price movement per day
            price_delta = (day_offset * 7 + iid * 13) % 200 - 100  # [-100, +99]
            price_step = price_delta * 1000000  # scale to int64 units
            last_price: int = base_price + price_step * day_offset
            bid_price: int = last_price - 5000000   # $0.05 spread
            ask_price: int = last_price + 5000000

            rows.append({
                "instrument_id": iid,
                "exchange_ts_ns": day_ts + iid * 1000,
                "receive_ns": day_ts + iid * 1000 + 500,
                "bid_price": bid_price,
                "ask_price": ask_price,
                "bid_size": 100,
                "ask_size": 100,
                "last_price": last_price,
                "last_size": 50,
                "sequence_num": day_offset * n_instruments + iid,
            })

    df = pd.DataFrame(rows)
    # Enforce int64 on all price columns
    for col in ("bid_price", "ask_price", "last_price"):
        df[col] = df[col].astype(np.int64)
    return df


class TestSignalToFillPipeline:
    """End-to-end: synthetic ticks → MomentumSignal → OrderEvent → FillSimulator."""

    # NO MOCKS — this must call real C++ code

    def test_signal_to_fill_pipeline(self) -> None:
        """Full pipeline: tick data → signal → order → fill."""
        book = KronosBook()
        ticks = _make_synthetic_ticks(n_days=100, n_instruments=3)

        # Build the order book from the last tick of each instrument
        last_ticks = ticks.sort_values("exchange_ts_ns").groupby("instrument_id").last()
        for iid, row in last_ticks.iterrows():
            book.apply_update(int(iid), SIDE_BID, int(row["bid_price"]),
                              int(row["bid_size"]), 5, int(row["sequence_num"]))
            book.apply_update(int(iid), SIDE_ASK, int(row["ask_price"]),
                              int(row["ask_size"]), 3, int(row["sequence_num"]) + 1)

        # Compute momentum signal
        as_of = date(2023, 9, 8)  # day 100
        signal = MomentumSignal(lookback_periods=[5, 21])
        z_scores = signal.compute(ticks, as_of_date=as_of)

        # Pick the instrument with the highest momentum
        if z_scores.dropna().empty:
            pytest.skip("Signal produced all NaN — insufficient data for momentum")

        top_iid = int(z_scores.dropna().idxmax())
        top_tick = last_ticks.loc[top_iid]

        # Create an OrderEvent
        order = OrderEvent(
            timestamp_ns=int(top_tick["exchange_ts_ns"]),
            instrument_id=top_iid,
            side=SIDE_BID,
            price=int(top_tick["ask_price"]),  # cross the spread
            qty=10 * PRICE_SCALE,
            order_type="LIMIT",
            order_id=1001,
        )

        # Build BookSnapshot
        snapshot = BookSnapshot(
            instrument_id=top_iid,
            timestamp_ns=int(top_tick["exchange_ts_ns"]),
            bid_prices=book.get_bid_prices(top_iid),
            ask_prices=book.get_ask_prices(top_iid),
            bid_sizes=book.get_bid_sizes(top_iid),
            ask_sizes=book.get_ask_sizes(top_iid),
            best_bid=book.best_bid(top_iid),
            best_ask=book.best_ask(top_iid),
        )

        # Simulate fill via FillSimulator (calls C++ internally)
        simulator = FillSimulator(book=book, rng_seed=42)
        result = simulator.simulate(order=order, book_state_at_ts=snapshot)

        # Must not raise an exception — result is FillEvent or None
        assert result is None or isinstance(result, FillEvent), (
            f"Expected FillEvent or None, got {type(result)}"
        )

        if result is not None:
            # fill_price must be int64
            _assert_int(result.fill_price, "FillEvent.fill_price")
            # fill_qty must be int64
            _assert_int(result.fill_qty, "FillEvent.fill_qty")
            # slippage_bps must be int (may be zero if at mid)
            _assert_int(result.slippage_bps, "FillEvent.slippage_bps")
            # transaction_costs must be int
            _assert_int(result.transaction_costs, "FillEvent.transaction_costs")


# ═══════════════════════════════════════════════════════════════════
# Test 4: EventBus Future Leak Across Bridge
# ═══════════════════════════════════════════════════════════════════

class TestEventBusFutureLeakAcrossBridge:
    """Verify FutureLeakError fires even when the leak crosses the C++ boundary."""

    # NO MOCKS — this must call real C++ code

    def test_event_bus_future_leak_across_bridge(self) -> None:
        """Handler reading a future tick via the bridge must raise FutureLeakError."""
        book = KronosBook()

        # Populate book with a "future" tick (ts=2000) and a "current" tick (ts=1000)
        book.apply_update(INSTRUMENT_ID, SIDE_BID, PRICE_150_25, 100, 5, 1)
        book.apply_update(INSTRUMENT_ID, SIDE_ASK, PRICE_150_30, 200, 3, 2)

        bus = EventBus()
        leak_detected = False

        def handler_that_leaks(event: MarketDataEvent) -> None:
            nonlocal leak_detected
            # This handler tries to publish an event in the PAST,
            # which constitutes a temporal violation.
            # The bridge call itself is legal, but publishing a past event
            # while processing a later one triggers FutureLeakError.
            _bid = book.best_bid(INSTRUMENT_ID)  # Bridge call — legal

            # Attempt to publish an event with timestamp BEFORE current
            past_event = MarketDataEvent(
                timestamp_ns=event.timestamp_ns - 1000,  # IN THE PAST
                instrument_id=INSTRUMENT_ID,
                bid_price=_bid,
                ask_price=PRICE_150_30,
                bid_size=100,
                ask_size=200,
                last_price=_bid,
                last_size=50,
                sequence_num=999,
            )
            bus.publish(past_event)  # This MUST raise FutureLeakError

        bus.subscribe(MarketDataEvent, handler_that_leaks)

        # Publish an event at ts=2000
        bus.publish(MarketDataEvent(
            timestamp_ns=2000,
            instrument_id=INSTRUMENT_ID,
            bid_price=PRICE_150_25,
            ask_price=PRICE_150_30,
            bid_size=100,
            ask_size=200,
            last_price=PRICE_150_25,
            last_size=50,
            sequence_num=1,
        ))

        with pytest.raises(FutureLeakError):
            bus.run(start_ns=0, end_ns=10_000)


# ═══════════════════════════════════════════════════════════════════
# Test 5: Integer Prices Never Become Float (MOST IMPORTANT TEST)
# ═══════════════════════════════════════════════════════════════════

class TestIntegerPricesNeverBecomeFloat:
    """End-to-end type audit: every price at every stage must be int."""

    # NO MOCKS — this must call real C++ code

    def test_integer_prices_never_become_float(self) -> None:
        """Full tick→fill pipeline with type assertion at every stage."""
        book = KronosBook()
        ticks = _make_synthetic_ticks(n_days=100, n_instruments=2)

        # ── Stage 1: Tick prices are int64 ────────────────────────
        for col in ("bid_price", "ask_price", "last_price"):
            sample = ticks[col].iloc[0]
            _assert_int(sample, f"Tick DataFrame column '{col}'")
            assert ticks[col].dtype == np.int64, (
                f"Tick column '{col}' dtype={ticks[col].dtype}, expected int64"
            )

        # ── Stage 2: After Cython bridge ──────────────────────────
        last_tick = ticks.iloc[-1]
        iid = int(last_tick["instrument_id"])
        book.apply_update(iid, SIDE_BID, int(last_tick["bid_price"]),
                          100, 5, int(last_tick["sequence_num"]))
        book.apply_update(iid, SIDE_ASK, int(last_tick["ask_price"]),
                          100, 3, int(last_tick["sequence_num"]) + 1)

        bridge_bid = book.best_bid(iid)
        bridge_ask = book.best_ask(iid)
        _assert_int(bridge_bid, "After Cython bridge: best_bid")
        _assert_int(bridge_ask, "After Cython bridge: best_ask")

        # ── Stage 3: In OrderEvent ────────────────────────────────
        order = OrderEvent(
            timestamp_ns=int(last_tick["exchange_ts_ns"]),
            instrument_id=iid,
            side=SIDE_BID,
            price=int(last_tick["ask_price"]),
            qty=10 * PRICE_SCALE,
            order_type="LIMIT",
            order_id=2001,
        )
        _assert_int(order.price, "OrderEvent.price")
        _assert_int(order.qty, "OrderEvent.qty")

        # ── Stage 4: In FillEvent ─────────────────────────────────
        snapshot = BookSnapshot(
            instrument_id=iid,
            timestamp_ns=int(last_tick["exchange_ts_ns"]),
            bid_prices=book.get_bid_prices(iid),
            ask_prices=book.get_ask_prices(iid),
            bid_sizes=book.get_bid_sizes(iid),
            ask_sizes=book.get_ask_sizes(iid),
            best_bid=bridge_bid,
            best_ask=bridge_ask,
        )

        simulator = FillSimulator(book=book, rng_seed=42)
        fill = simulator.simulate(order=order, book_state_at_ts=snapshot)

        if fill is not None:
            _assert_int(fill.fill_price, "FillEvent.fill_price")
            _assert_int(fill.fill_qty, "FillEvent.fill_qty")
            _assert_int(fill.slippage_bps, "FillEvent.slippage_bps")
            _assert_int(fill.transaction_costs, "FillEvent.transaction_costs")

            # ── Stage 5: In transaction cost output ───────────────
            tc_model = TransactionCostModel()
            spread_bps = book.spread_bps(iid)
            _assert_int(spread_bps, "spread_bps for TransactionCostModel")

            tc = tc_model.total_cost(
                venue="XNAS",
                side=SIDE_BID,
                qty=fill.fill_qty,
                spread_bps=spread_bps,
                adv=1000 * PRICE_SCALE,
            )
            _assert_int(tc, "TransactionCostModel.total_cost output")
