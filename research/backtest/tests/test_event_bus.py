"""
test_event_bus.py -- Tests for the strictly chronological event bus.

Verifies:
  1. FutureLeakError is RAISED (not logged) on any lookahead access.
  2. Events are processed in strict ascending timestamp_ns order.
"""

from __future__ import annotations

import pytest

from research.backtest.event_bus import (
    EventBus,
    FillEvent,
    FutureLeakError,
    MarketDataEvent,
    OrderEvent,
    SignalEvent,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_market_event(ts_ns: int, instrument_id: int = 1) -> MarketDataEvent:
    return MarketDataEvent(
        timestamp_ns=ts_ns,
        instrument_id=instrument_id,
        bid_price=100_00000000,
        ask_price=101_00000000,
        bid_size=100,
        ask_size=100,
        last_price=100_50000000,
        last_size=10,
        sequence_num=ts_ns,
    )


# ---------------------------------------------------------------------------
# Test: FutureLeakError raised on lookahead
# ---------------------------------------------------------------------------

class TestFutureLeakError:
    """Verify FutureLeakError is raised, not just logged."""

    def test_handler_publishing_past_event_raises(self):
        """A handler that publishes an event with ts < current must raise."""
        bus = EventBus()
        violations = []

        def leaky_handler(event: MarketDataEvent) -> None:
            # Try to publish an event in the PAST (ts=50 while processing ts=100).
            past_event = _make_market_event(ts_ns=50, instrument_id=99)
            bus.publish(past_event)  # This MUST raise FutureLeakError

        bus.subscribe(MarketDataEvent, leaky_handler)
        bus.publish(_make_market_event(ts_ns=100))

        with pytest.raises(FutureLeakError) as exc_info:
            bus.run(start_ns=0, end_ns=200)

        # Verify the error contains the right timestamps.
        assert exc_info.value.current_ts == 100
        assert exc_info.value.violation_ts == 50

    def test_handler_publishing_future_event_is_ok(self):
        """A handler that publishes an event at ts >= current is fine."""
        bus = EventBus()
        processed = []

        def good_handler(event: MarketDataEvent) -> None:
            if event.instrument_id == 1:
                # Publish a future event -- this is allowed.
                future_event = _make_market_event(ts_ns=200, instrument_id=2)
                bus.publish(future_event)

        def collector(event: MarketDataEvent) -> None:
            processed.append(event.timestamp_ns)

        bus.subscribe(MarketDataEvent, good_handler)
        bus.subscribe(MarketDataEvent, collector)
        bus.publish(_make_market_event(ts_ns=100))

        bus.run(start_ns=0, end_ns=300)

        # Both events should have been processed.
        assert 100 in processed
        assert 200 in processed

    def test_handler_publishing_same_timestamp_is_ok(self):
        """Publishing at the same timestamp as current is allowed."""
        bus = EventBus()
        processed = []

        def same_ts_handler(event: MarketDataEvent) -> None:
            if event.instrument_id == 1:
                same_ts_event = _make_market_event(ts_ns=100, instrument_id=2)
                bus.publish(same_ts_event)

        def collector(event: MarketDataEvent) -> None:
            processed.append((event.timestamp_ns, event.instrument_id))

        bus.subscribe(MarketDataEvent, same_ts_handler)
        bus.subscribe(MarketDataEvent, collector)
        bus.publish(_make_market_event(ts_ns=100, instrument_id=1))

        bus.run(start_ns=0, end_ns=200)

        assert (100, 1) in processed
        assert (100, 2) in processed


# ---------------------------------------------------------------------------
# Test: Strict timestamp ordering
# ---------------------------------------------------------------------------

class TestStrictTimestampOrdering:
    """Verify events are always processed in ascending timestamp_ns order."""

    def test_events_processed_in_order(self):
        """Events published out of order must still be processed in order."""
        bus = EventBus()
        processed_timestamps: list[int] = []

        def collector(event: MarketDataEvent) -> None:
            processed_timestamps.append(event.timestamp_ns)

        bus.subscribe(MarketDataEvent, collector)

        # Publish out of order.
        bus.publish(_make_market_event(ts_ns=300))
        bus.publish(_make_market_event(ts_ns=100))
        bus.publish(_make_market_event(ts_ns=200))
        bus.publish(_make_market_event(ts_ns=50))
        bus.publish(_make_market_event(ts_ns=250))

        bus.run(start_ns=0, end_ns=500)

        assert processed_timestamps == [50, 100, 200, 250, 300]

    def test_monotonic_processing(self):
        """No event should be processed before an earlier-timestamped event."""
        bus = EventBus()
        timestamps: list[int] = []

        def collector(event: MarketDataEvent) -> None:
            timestamps.append(event.timestamp_ns)

        bus.subscribe(MarketDataEvent, collector)

        # 10 events with random-ish timestamps.
        for ts in [500, 100, 900, 200, 700, 300, 800, 400, 600, 1000]:
            bus.publish(_make_market_event(ts_ns=ts))

        bus.run(start_ns=0, end_ns=2000)

        # Verify monotonically non-decreasing.
        for i in range(1, len(timestamps)):
            assert timestamps[i] >= timestamps[i - 1], (
                f"Timestamp ordering violated: {timestamps[i - 1]} -> {timestamps[i]}"
            )

    def test_window_boundaries_respected(self):
        """Events outside [start_ns, end_ns] should not be processed."""
        bus = EventBus()
        processed: list[int] = []

        def collector(event: MarketDataEvent) -> None:
            processed.append(event.timestamp_ns)

        bus.subscribe(MarketDataEvent, collector)

        bus.publish(_make_market_event(ts_ns=50))
        bus.publish(_make_market_event(ts_ns=100))
        bus.publish(_make_market_event(ts_ns=200))
        bus.publish(_make_market_event(ts_ns=300))
        bus.publish(_make_market_event(ts_ns=400))

        bus.run(start_ns=100, end_ns=300)

        assert processed == [100, 200, 300]

    def test_multiple_event_types_ordered(self):
        """Different event types at different timestamps are still ordered."""
        bus = EventBus()
        processed: list[tuple[str, int]] = []

        def on_md(event: MarketDataEvent) -> None:
            processed.append(("MD", event.timestamp_ns))

        def on_signal(event: SignalEvent) -> None:
            processed.append(("SIG", event.timestamp_ns))

        bus.subscribe(MarketDataEvent, on_md)
        bus.subscribe(SignalEvent, on_signal)

        bus.publish(_make_market_event(ts_ns=200))
        bus.publish(SignalEvent(
            timestamp_ns=100, instrument_id=1,
            signal_name="momentum", signal_value=1.5,
        ))
        bus.publish(_make_market_event(ts_ns=300))
        bus.publish(SignalEvent(
            timestamp_ns=150, instrument_id=1,
            signal_name="reversion", signal_value=-0.5,
        ))

        bus.run(start_ns=0, end_ns=500)

        timestamps = [t for _, t in processed]
        assert timestamps == [100, 150, 200, 300]
