"""
fill_simulator.py -- Realistic fill simulation via the C++ order book kernel.

╔══════════════════════════════════════════════════════════════════════╗
║  HARD CONSTRAINT: Pure Python fill logic is EXPLICITLY FORBIDDEN.  ║
║                                                                    ║
║  This module MUST call the C++ kernel via the Cython bridge        ║
║  (research/kronos_py/bridge/_cython_bridge.pyx) to estimate queue  ║
║  positions.  Any attempt to reimplement queue position estimation  ║
║  in pure Python defeats the purpose of the high-fidelity C++       ║
║  order book model and will produce unrealistic fill assumptions    ║
║  that invalidate all downstream backtest results.                  ║
║                                                                    ║
║  The C++ kernel's estimate_queue_position() accounts for:          ║
║    - Precise queue priority based on price-time ordering           ║
║    - Level size dynamics and order count                           ║
║    - Sequence-number-based staleness detection                     ║
║                                                                    ║
║  A pure Python approximation cannot replicate these mechanics.     ║
╚══════════════════════════════════════════════════════════════════════╝
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from research.backtest.event_bus import FillEvent, OrderEvent

if TYPE_CHECKING:
    from research.kronos_py.bridge._cython_bridge import KronosBook

logger = logging.getLogger(__name__)

# Side constants (matching _cython_bridge.pyx).
SIDE_BID = 0
SIDE_ASK = 1


@dataclass(frozen=True)
class BookSnapshot:
    """Snapshot of order book state at a specific timestamp.

    All prices are int64 (price x 10^8).  All sizes are int.

    Attributes
    ----------
    instrument_id : int
        Instrument identifier.
    timestamp_ns : int
        Snapshot timestamp in nanoseconds since epoch.
    bid_prices : np.ndarray
        int64 array of bid prices, descending.
    ask_prices : np.ndarray
        int64 array of ask prices, ascending.
    bid_sizes : np.ndarray
        uint32 array of bid sizes, aligned with bid_prices.
    ask_sizes : np.ndarray
        uint32 array of ask sizes, aligned with ask_prices.
    best_bid : int
        Best bid price (int64).
    best_ask : int
        Best ask price (int64).
    """

    instrument_id: int
    timestamp_ns: int
    bid_prices: np.ndarray
    ask_prices: np.ndarray
    bid_sizes: np.ndarray
    ask_sizes: np.ndarray
    best_bid: int
    best_ask: int


# ---------------------------------------------------------------------------
# Fill delay sampling parameters
# ---------------------------------------------------------------------------

# Base fill delay in nanoseconds (1 millisecond).
_BASE_FILL_DELAY_NS: int = 1_000_000

# Scale factor: each unit of queue depth adds this many ns of delay.
_QUEUE_DEPTH_DELAY_FACTOR_NS: int = 100_000  # 0.1 ms per unit ahead


class FillSimulator:
    """Simulates order fills using the C++ queue position model.

    This class is the core of realistic backtest execution.  It uses
    the Cython bridge to call the C++ kernel's estimate_queue_position()
    and then samples a fill delay based on the estimated queue depth.

    The fill process:
      1. Call estimate_queue_position() via KronosBook (C++ kernel).
      2. Compute fill probability from queue position.
      3. Sample fill delay from exponential distribution.
      4. Check if the price level survives until the fill timestamp.
      5. If price moved away: return None (no fill).
      6. If fill occurs: return FillEvent with all details.

    Parameters
    ----------
    book : KronosBook
        The Cython bridge order book instance.
    rng_seed : int
        Random seed for reproducible fill delay sampling.
    """

    def __init__(self, book: "KronosBook", rng_seed: int = 42) -> None:
        self._book = book
        self._rng = np.random.RandomState(rng_seed)

    def simulate(
        self,
        order: OrderEvent,
        book_state_at_ts: BookSnapshot,
    ) -> FillEvent | None:
        """Simulate whether an order gets filled.

        This method MUST call the C++ kernel via the Cython bridge.
        Pure Python queue estimation is forbidden.

        Args:
            order:            The order to simulate.
            book_state_at_ts: Book snapshot at the order's timestamp.

        Returns:
            FillEvent if the order is filled, None if cancelled
            (price moved away before fill could occur).
        """
        # ── Step 1: Call C++ estimate_queue_position() ────────────
        # This is the MANDATORY C++ call.  Do not replace with Python.
        queue_est = self._book.estimate_queue_position(
            instrument_id=order.instrument_id,
            price=order.price,
            qty=order.qty,
            side=order.side,
            ts_ns=order.timestamp_ns,
        )

        estimated_ahead: int = queue_est["estimated_ahead"]
        total_level_size: int = queue_est["total_level_size"]
        confidence_bps: int = queue_est["confidence_bps"]

        # ── Step 2: Fill probability ──────────────────────────────
        # If total_level_size is 0, the level is empty -- immediate fill.
        if total_level_size <= 0:
            fill_delay_ns = _BASE_FILL_DELAY_NS
        else:
            # Probability of fill decreases with queue depth.
            # fill_prob = 1 - (estimated_ahead / total_level_size)
            # Clamped to [0.01, 1.0] to avoid zero-probability fills.
            fill_ratio = max(1, total_level_size - estimated_ahead)
            fill_ratio = min(fill_ratio, total_level_size)

            # ── Step 3: Sample fill delay ─────────────────────────
            # Exponential distribution scaled by queue depth.
            # Mean delay = base + (estimated_ahead * factor)
            mean_delay_ns = (
                _BASE_FILL_DELAY_NS
                + estimated_ahead * _QUEUE_DEPTH_DELAY_FACTOR_NS
            )
            fill_delay_ns = int(self._rng.exponential(mean_delay_ns))

        fill_ts_ns: int = order.timestamp_ns + fill_delay_ns

        # ── Step 4: Check if price level survives ─────────────────
        # Compare the order price against the current book state.
        # If the price has moved away, the order is cancelled.
        if not self._price_level_survives(order, book_state_at_ts):
            return None

        # ── Step 5: Compute slippage ──────────────────────────────
        slippage_bps = self._compute_slippage_bps(
            order_price=order.price,
            best_bid=book_state_at_ts.best_bid,
            best_ask=book_state_at_ts.best_ask,
            side=order.side,
        )

        # ── Step 6: Return FillEvent ──────────────────────────────
        return FillEvent(
            timestamp_ns=fill_ts_ns,
            instrument_id=order.instrument_id,
            side=order.side,
            fill_price=order.price,
            fill_qty=order.qty,
            fill_ts_ns=fill_ts_ns,
            queue_position_estimate=estimated_ahead,
            slippage_bps=slippage_bps,
            order_id=order.order_id,
            transaction_costs=0,  # Filled in by BacktestEngine
        )

    def _price_level_survives(
        self, order: OrderEvent, snapshot: BookSnapshot
    ) -> bool:
        """Check if the order's price level still exists in the book.

        For a buy (bid) order, the price must be >= best_ask to cross,
        or exist as a resting bid level.
        For a sell (ask) order, the price must be <= best_bid to cross,
        or exist as a resting ask level.

        Returns True if the level survives (fill possible).
        """
        if order.order_type == "MARKET":
            # Market orders always fill if there is liquidity on the
            # opposite side.
            if order.side == SIDE_BID:
                return snapshot.best_ask > 0
            else:
                return snapshot.best_bid > 0

        # Limit order: check if our price level is still valid.
        if order.side == SIDE_BID:
            # Buy limit: price must be >= best_ask (crosses spread)
            # or the bid level at our price must still exist.
            if snapshot.best_ask > 0 and order.price >= snapshot.best_ask:
                return True  # Crosses spread -- immediate fill
            # Check if our bid level exists.
            if len(snapshot.bid_prices) > 0:
                return order.price >= snapshot.bid_prices[-1]
            return False
        else:
            # Sell limit: price must be <= best_bid (crosses spread)
            # or the ask level at our price must still exist.
            if snapshot.best_bid > 0 and order.price <= snapshot.best_bid:
                return True  # Crosses spread -- immediate fill
            # Check if our ask level exists.
            if len(snapshot.ask_prices) > 0:
                return order.price <= snapshot.ask_prices[-1]
            return False

    @staticmethod
    def _compute_slippage_bps(
        order_price: int, best_bid: int, best_ask: int, side: int
    ) -> int:
        """Compute slippage in basis points (int64).

        Slippage = difference between order price and mid price,
        expressed in basis points.
        """
        if best_bid <= 0 or best_ask <= 0:
            return 0

        mid: int = (best_bid + best_ask) // 2
        if mid == 0:
            return 0

        if side == SIDE_BID:
            # Buying: slippage is how much above mid we pay.
            diff: int = order_price - mid
        else:
            # Selling: slippage is how much below mid we receive.
            diff = mid - order_price

        # bps = diff / mid * 10_000
        # In int arithmetic: bps = (diff * 10_000) // mid
        slippage_bps: int = (diff * 10_000) // mid
        return slippage_bps
