"""
event_bus.py — Strictly chronological event bus for backtesting.

All events carry a timestamp_ns (uint64 semantics, stored as Python int).
The EventBus processes events in strict ascending timestamp order.
Handlers CANNOT publish events with timestamp_ns < current processing time;
doing so raises FutureLeakError immediately.

Design invariant: If a handler could read data from the future, the backtest
is invalidated. We crash rather than produce silently wrong results.
"""

from __future__ import annotations

import heapq
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class FutureLeakError(Exception):
    """Raised when a handler attempts to violate chronological ordering.

    This occurs when:
      - A handler publishes an event with timestamp_ns < the currently
        processing event's timestamp_ns (creating a past event).
      - A handler somehow accesses data from a future timestamp.

    This is a FATAL error. The backtest must be aborted.
    """

    def __init__(self, current_ts: int, violation_ts: int, detail: str = ""):
        msg = (
            f"Future leak detected: handler at timestamp_ns={current_ts} "
            f"attempted to interact with timestamp_ns={violation_ts}. "
            f"Chronological ordering violated."
        )
        if detail:
            msg += f" Detail: {detail}"
        super().__init__(msg)
        self.current_ts = current_ts
        self.violation_ts = violation_ts


# ---------------------------------------------------------------------------
# Event dataclasses — all carry timestamp_ns: int (uint64 semantics)
# ---------------------------------------------------------------------------

@dataclass(frozen=True, order=False)
class MarketDataEvent:
    """A single market data tick update."""
    timestamp_ns: int
    instrument_id: int
    bid_price: int        # int64 — price × 10^8
    ask_price: int        # int64 — price × 10^8
    bid_size: int
    ask_size: int
    last_price: int       # int64 — price × 10^8
    last_size: int
    sequence_num: int


@dataclass(frozen=True, order=False)
class SignalEvent:
    """A computed signal value for an instrument."""
    timestamp_ns: int
    instrument_id: int
    signal_name: str
    signal_value: float   # z-score or raw signal value


@dataclass(frozen=True, order=False)
class OrderEvent:
    """An order to be submitted to the fill simulator."""
    timestamp_ns: int
    instrument_id: int
    side: int             # 0 = Bid/Buy, 1 = Ask/Sell
    price: int            # int64 — limit price × 10^8
    qty: int              # int64 — quantity × 10^8
    order_type: str       # "LIMIT", "MARKET"
    order_id: int


@dataclass(frozen=True, order=False)
class FillEvent:
    """Confirmation that an order was filled."""
    timestamp_ns: int
    instrument_id: int
    side: int
    fill_price: int       # int64 — price × 10^8
    fill_qty: int         # int64 — quantity × 10^8
    fill_ts_ns: int       # actual fill timestamp (may differ from order ts)
    queue_position_estimate: int
    slippage_bps: int     # int64 — slippage in basis points
    order_id: int
    transaction_costs: int  # int64 — total cost in price units × 10^8


@dataclass(frozen=True, order=False)
class PositionUpdateEvent:
    """Position change notification after a fill."""
    timestamp_ns: int
    instrument_id: int
    old_qty: int          # int64
    new_qty: int          # int64
    avg_price: int        # int64 — volume-weighted average price × 10^8


@dataclass(frozen=True, order=False)
class RiskCheckEvent:
    """Risk check result at bar boundaries."""
    timestamp_ns: int
    instrument_id: int
    check_type: str       # e.g., "MAX_POSITION", "DRAWDOWN", "CONCENTRATION"
    passed: bool
    message: str


# ---------------------------------------------------------------------------
# _EventWrapper — for heapq ordering
# ---------------------------------------------------------------------------

_event_counter: int = 0


@dataclass(order=True)
class _EventWrapper:
    """Wrapper providing stable (timestamp, insertion_order) sorting."""
    timestamp_ns: int
    insertion_order: int
    event: Any = field(compare=False)


# ---------------------------------------------------------------------------
# EventBus
# ---------------------------------------------------------------------------

# Type alias for event handlers.
EventHandler = Callable[[Any], None]


class EventBus:
    """Strictly chronological event bus for backtesting.

    Events are processed in ascending timestamp_ns order.  When a handler
    is executing, the bus enforces that any newly published event has
    timestamp_ns >= the current event's timestamp_ns.  Violation raises
    FutureLeakError immediately.

    Usage::

        bus = EventBus()
        bus.subscribe(MarketDataEvent, my_handler)
        bus.publish(MarketDataEvent(timestamp_ns=100, ...))
        bus.run(start_ns=0, end_ns=999)
    """

    def __init__(self) -> None:
        self._handlers: dict[type, list[EventHandler]] = {}
        self._queue: list[_EventWrapper] = []
        self._counter: int = 0

        # Temporal enforcement state.
        self._current_ts: int | None = None
        self._processing: bool = False

    def subscribe(self, event_type: type, handler: EventHandler) -> None:
        """Register a handler for a specific event type.

        Args:
            event_type: The event dataclass type to listen for.
            handler:    Callable accepting a single event instance.
        """
        self._handlers.setdefault(event_type, []).append(handler)

    def publish(self, event: Any) -> None:
        """Add an event to the queue.

        If called during handler execution (i.e., the bus is processing),
        the event's timestamp_ns must be >= the current processing timestamp.
        Otherwise, FutureLeakError is raised.

        Args:
            event: An event dataclass instance with a ``timestamp_ns`` field.

        Raises:
            FutureLeakError: If the event's timestamp_ns < current processing
                timestamp (indicates a handler is creating a past event,
                which would violate chronological ordering).
        """
        ts = event.timestamp_ns

        # Enforce: handlers cannot create events in the past.
        if self._processing and self._current_ts is not None:
            if ts < self._current_ts:
                raise FutureLeakError(
                    current_ts=self._current_ts,
                    violation_ts=ts,
                    detail=(
                        f"Handler published {type(event).__name__} with "
                        f"timestamp_ns={ts} while processing event at "
                        f"timestamp_ns={self._current_ts}."
                    ),
                )

        wrapper = _EventWrapper(
            timestamp_ns=ts,
            insertion_order=self._counter,
            event=event,
        )
        self._counter += 1
        heapq.heappush(self._queue, wrapper)

    def run(self, start_ns: int, end_ns: int) -> None:
        """Process all queued events within [start_ns, end_ns] in order.

        Events outside this range are skipped (but not discarded from
        the queue if they are past end_ns — they simply stop processing).

        Args:
            start_ns: Start of the processing window (inclusive).
            end_ns:   End of the processing window (inclusive).

        Raises:
            FutureLeakError: If any handler violates chronological ordering.
        """
        self._processing = True
        self._current_ts = start_ns

        try:
            while self._queue:
                # Peek at the next event.
                wrapper = self._queue[0]

                # Skip events before the window.
                if wrapper.timestamp_ns < start_ns:
                    heapq.heappop(self._queue)
                    continue

                # Stop at events beyond the window.
                if wrapper.timestamp_ns > end_ns:
                    break

                # Pop and process.
                wrapper = heapq.heappop(self._queue)
                event = wrapper.event

                # Update the current timestamp — must be monotonically
                # non-decreasing by construction of the heap.
                self._current_ts = wrapper.timestamp_ns

                # Dispatch to handlers.
                event_type = type(event)
                handlers = self._handlers.get(event_type, [])
                for handler in handlers:
                    handler(event)

        finally:
            self._processing = False
            self._current_ts = None

    @property
    def pending_count(self) -> int:
        """Number of events remaining in the queue."""
        return len(self._queue)

    def clear(self) -> None:
        """Remove all pending events and reset counter."""
        self._queue.clear()
        self._counter = 0
        self._current_ts = None
        self._processing = False
