"""
backtest_engine.py -- Event-driven backtesting engine for Kronos.

Orchestrates the full backtest loop:
  1. Build survivorship-bias-free universe (as_of_date enforced).
  2. Load tick data with lookahead prevention (as_of_date enforced).
  3. Feed ticks chronologically through the EventBus.
  4. Route signals to strategy, orders to fill simulator, fills to
     position tracking.
  5. Compute performance metrics and return BacktestResult.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Protocol, runtime_checkable

import numpy as np
import pandas as pd

from research.backtest.backtest_result import BacktestMetrics, BacktestResult
from research.backtest.event_bus import (
    EventBus,
    FillEvent,
    MarketDataEvent,
    OrderEvent,
    PositionUpdateEvent,
    RiskCheckEvent,
    SignalEvent,
)
from research.backtest.fill_simulator import BookSnapshot, FillSimulator
from research.backtest.transaction_costs import TransactionCostModel

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Strategy Protocol
# ---------------------------------------------------------------------------

@runtime_checkable
class Strategy(Protocol):
    """Protocol that all trading strategies must implement."""

    def on_signal(
        self,
        signal_event: SignalEvent,
        book_snapshot: BookSnapshot,
    ) -> list[OrderEvent]:
        """Generate orders in response to a signal.

        Args:
            signal_event:  The signal that triggered this call.
            book_snapshot: Current book state for the instrument.

        Returns:
            List of OrderEvent instances to submit.
        """
        ...

    def on_market_data(
        self,
        event: MarketDataEvent,
    ) -> list[SignalEvent]:
        """Process market data and optionally emit signal events.

        Args:
            event: Market data tick event.

        Returns:
            List of SignalEvent instances (may be empty).
        """
        ...


# ---------------------------------------------------------------------------
# Position tracker (internal)
# ---------------------------------------------------------------------------

@dataclass
class _Position:
    """Internal mutable position state for a single instrument."""
    instrument_id: int
    qty: int = 0           # int64, net position
    avg_price: int = 0     # int64, VWAP entry price x 10^8
    realized_pnl: int = 0  # int64, cumulative realized PnL


# ---------------------------------------------------------------------------
# BacktestEngine
# ---------------------------------------------------------------------------

class BacktestEngine:
    """Event-driven backtesting engine.

    Parameters
    ----------
    strategy : Strategy
        Trading strategy implementing the Strategy protocol.
    universe : pd.DataFrame | None
        Pre-built universe DataFrame, or None to build via universe_builder.
    start_date : date
        Backtest start date.
    end_date : date
        Backtest end date.
    as_of_date : date
        Observation point for survivorship-bias-free universe construction
        and lookahead prevention in tick loading.
    initial_capital : int
        Starting capital in price units x 10^8 (int64).
    venue : str
        Default exchange venue code for transaction cost calculation.
    rng_seed : int
        Random seed for fill simulator reproducibility.
    """

    def __init__(
        self,
        strategy: Strategy,
        universe: pd.DataFrame | None,
        start_date: date,
        end_date: date,
        as_of_date: date,
        initial_capital: int,
        venue: str = "XNAS",
        rng_seed: int = 42,
    ) -> None:
        self.strategy = strategy
        self._universe_df = universe
        self.start_date = start_date
        self.end_date = end_date
        self.as_of_date = as_of_date
        self.initial_capital = initial_capital
        self.venue = venue
        self.rng_seed = rng_seed

        # State initialized in run().
        self._positions: dict[int, _Position] = {}
        self._equity: int = initial_capital
        self._equity_snapshots: list[tuple[int, int]] = []  # (ts_ns, equity)
        self._fill_log: list[dict] = []
        self._position_snapshots: list[dict] = []
        self._total_costs: int = 0
        self._order_counter: int = 0
        self._order_ts_by_id: dict[int, int] = {}  # order_id -> order timestamp

    def run(
        self,
        ticks: pd.DataFrame | None = None,
        book: object | None = None,
    ) -> BacktestResult:
        """Execute the full backtest.

        Args:
            ticks: Pre-loaded tick DataFrame. If None, loads via tick_loader
                   (requires ClickHouse).
            book:  Pre-initialized KronosBook instance. If None, creates one.

        Returns:
            BacktestResult with equity curve, fills, positions, and metrics.
        """
        # ── Step 1: Build universe ────────────────────────────────
        universe_df = self._build_universe()
        instrument_ids = universe_df["instrument_id"].tolist()

        # ── Step 2: Load ticks ────────────────────────────────────
        tick_df = self._load_ticks(ticks, instrument_ids)

        # ── Step 3: Initialize book ───────────────────────────────
        kronos_book = self._init_book(book)

        # ── Step 4: Create components ─────────────────────────────
        fill_sim = FillSimulator(kronos_book, rng_seed=self.rng_seed)
        cost_model = TransactionCostModel()
        event_bus = EventBus()

        # ── Step 5: Convert ticks to MarketDataEvents ─────────────
        start_ns = self._date_to_ns(self.start_date)
        end_ns = self._date_to_ns(self.end_date, end_of_day=True)

        for _, row in tick_df.iterrows():
            event = MarketDataEvent(
                timestamp_ns=int(row["exchange_ts_ns"]),
                instrument_id=int(row["instrument_id"]),
                bid_price=int(row["bid_price"]),
                ask_price=int(row["ask_price"]),
                bid_size=int(row["bid_size"]),
                ask_size=int(row["ask_size"]),
                last_price=int(row["last_price"]),
                last_size=int(row["last_size"]),
                sequence_num=int(row["sequence_num"]),
            )
            event_bus.publish(event)

        # ── Step 6: Register handlers ─────────────────────────────

        def _on_market_data(event: MarketDataEvent) -> None:
            # Update the C++ order book.
            kronos_book.apply_update(
                instrument_id=event.instrument_id,
                side=0,  # bid
                price=event.bid_price,
                size=event.bid_size,
                num_orders=1,
                seq=event.sequence_num,
            )
            kronos_book.apply_update(
                instrument_id=event.instrument_id,
                side=1,  # ask
                price=event.ask_price,
                size=event.ask_size,
                num_orders=1,
                seq=event.sequence_num,
            )

            # Record equity snapshot.
            self._equity_snapshots.append((event.timestamp_ns, self._equity))

            # Let strategy process market data and generate signals.
            signals = self.strategy.on_market_data(event)
            for sig in signals:
                event_bus.publish(sig)

        def _on_signal(event: SignalEvent) -> None:
            # Build book snapshot.
            snapshot = self._build_snapshot(kronos_book, event.instrument_id, event.timestamp_ns)
            # Let strategy generate orders.
            orders = self.strategy.on_signal(event, snapshot)
            for order in orders:
                event_bus.publish(order)

        def _on_order(event: OrderEvent) -> None:
            # Build book snapshot and simulate fill.
            snapshot = self._build_snapshot(kronos_book, event.instrument_id, event.timestamp_ns)
            fill = fill_sim.simulate(event, snapshot)
            if fill is not None:
                # Compute transaction costs.
                spread_bps = kronos_book.spread_bps(event.instrument_id)
                adv = self._estimate_adv(event.instrument_id, tick_df)
                costs = cost_model.total_cost(
                    venue=self.venue,
                    side=fill.side,
                    qty=fill.fill_qty,
                    spread_bps=spread_bps,
                    adv=adv,
                    instrument_id=fill.instrument_id,
                )
                # Create fill with costs attached.
                fill = FillEvent(
                    timestamp_ns=fill.timestamp_ns,
                    instrument_id=fill.instrument_id,
                    side=fill.side,
                    fill_price=fill.fill_price,
                    fill_qty=fill.fill_qty,
                    fill_ts_ns=fill.fill_ts_ns,
                    queue_position_estimate=fill.queue_position_estimate,
                    slippage_bps=fill.slippage_bps,
                    order_id=fill.order_id,
                    transaction_costs=costs,
                )
                # Stash the original order timestamp for fill delay tracking.
                self._order_ts_by_id[event.order_id] = event.timestamp_ns
                event_bus.publish(fill)

        def _on_fill(event: FillEvent) -> None:
            self._update_position(event)
            self._equity -= event.transaction_costs
            self._total_costs += event.transaction_costs
            order_ts = self._order_ts_by_id.get(event.order_id, event.timestamp_ns)
            self._fill_log.append({
                "timestamp_ns": event.timestamp_ns,
                "order_ts_ns": order_ts,
                "instrument_id": event.instrument_id,
                "side": event.side,
                "fill_price": event.fill_price,
                "fill_qty": event.fill_qty,
                "fill_ts_ns": event.fill_ts_ns,
                "queue_position_estimate": event.queue_position_estimate,
                "slippage_bps": event.slippage_bps,
                "order_id": event.order_id,
                "transaction_costs": event.transaction_costs,
            })

        event_bus.subscribe(MarketDataEvent, _on_market_data)
        event_bus.subscribe(SignalEvent, _on_signal)
        event_bus.subscribe(OrderEvent, _on_order)
        event_bus.subscribe(FillEvent, _on_fill)

        # ── Step 7: Run ───────────────────────────────────────────
        event_bus.run(start_ns, end_ns)

        # ── Step 8: Build result ──────────────────────────────────
        return self._build_result()

    # -- Private helpers ──────────────────────────────────────────────

    def _build_universe(self) -> pd.DataFrame:
        """Build or return the universe DataFrame."""
        if self._universe_df is not None:
            return self._universe_df

        from data.ingestion.universe_builder import build_universe
        return build_universe(as_of_date=self.as_of_date)

    def _load_ticks(
        self,
        ticks: pd.DataFrame | None,
        instrument_ids: list[int],
    ) -> pd.DataFrame:
        """Load or return tick data."""
        if ticks is not None:
            return ticks

        from data.queries.tick_loader import load_ticks
        return load_ticks(
            instrument_ids=instrument_ids,
            start_date=self.start_date,
            end_date=self.end_date,
            as_of_date=self.as_of_date,
        )

    @staticmethod
    def _init_book(book: object | None) -> object:
        """Initialize or return the KronosBook."""
        if book is not None:
            return book
        from research.kronos_py.bridge._cython_bridge import KronosBook
        return KronosBook()

    @staticmethod
    def _build_snapshot(
        book: object, instrument_id: int, ts_ns: int
    ) -> BookSnapshot:
        """Build a BookSnapshot from the current KronosBook state."""
        bid_prices = book.get_bid_prices(instrument_id)
        ask_prices = book.get_ask_prices(instrument_id)
        bid_sizes = book.get_bid_sizes(instrument_id)
        ask_sizes = book.get_ask_sizes(instrument_id)
        return BookSnapshot(
            instrument_id=instrument_id,
            timestamp_ns=ts_ns,
            bid_prices=bid_prices,
            ask_prices=ask_prices,
            bid_sizes=bid_sizes,
            ask_sizes=ask_sizes,
            best_bid=book.best_bid(instrument_id),
            best_ask=book.best_ask(instrument_id),
        )

    @staticmethod
    def _estimate_adv(instrument_id: int, tick_df: pd.DataFrame) -> int:
        """Estimate average daily volume from tick data."""
        inst_ticks = tick_df[tick_df["instrument_id"] == instrument_id]
        if inst_ticks.empty:
            return 1  # avoid division by zero
        total_volume = int(inst_ticks["last_size"].sum())
        # Approximate number of trading days.
        ts_range = inst_ticks["exchange_ts_ns"].max() - inst_ticks["exchange_ts_ns"].min()
        n_days = max(1, ts_range // 86_400_000_000_000)
        return max(1, total_volume // n_days)

    def _update_position(self, fill: FillEvent) -> None:
        """Update position state after a fill."""
        iid = fill.instrument_id
        if iid not in self._positions:
            self._positions[iid] = _Position(instrument_id=iid)

        pos = self._positions[iid]
        old_qty = pos.qty

        if fill.side == 0:  # Buy
            # Update VWAP.
            total_cost = pos.avg_price * pos.qty + fill.fill_price * fill.fill_qty
            pos.qty += fill.fill_qty
            if pos.qty != 0:
                pos.avg_price = total_cost // pos.qty
        else:  # Sell
            pos.qty -= fill.fill_qty
            if pos.qty == 0:
                pos.avg_price = 0

        self._position_snapshots.append({
            "timestamp_ns": fill.timestamp_ns,
            "instrument_id": iid,
            "old_qty": old_qty,
            "new_qty": pos.qty,
            "avg_price": pos.avg_price,
        })

    def _build_result(self) -> BacktestResult:
        """Assemble BacktestResult from collected state."""
        # Equity curve.
        if self._equity_snapshots:
            ts_arr = [s[0] for s in self._equity_snapshots]
            eq_arr = [s[1] for s in self._equity_snapshots]
            equity_curve = pd.Series(eq_arr, index=ts_arr, dtype=np.int64)
        else:
            equity_curve = pd.Series(dtype=np.int64)

        # Fills DataFrame.
        fills_df = pd.DataFrame(self._fill_log) if self._fill_log else pd.DataFrame()

        # Positions DataFrame.
        pos_df = pd.DataFrame(self._position_snapshots) if self._position_snapshots else pd.DataFrame()

        # Metrics.
        metrics = BacktestResult.compute_metrics(
            equity_curve=equity_curve,
            fills=fills_df,
            initial_capital=self.initial_capital,
            total_transaction_costs=self._total_costs,
        )

        return BacktestResult(
            equity_curve=equity_curve,
            fills=fills_df,
            positions=pos_df,
            metrics=metrics,
        )

    @staticmethod
    def _date_to_ns(d: date, end_of_day: bool = False) -> int:
        """Convert a date to nanoseconds since epoch (UTC)."""
        dt = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        ns = int(dt.timestamp() * 1_000_000_000)
        if end_of_day:
            ns += 86_400_000_000_000 - 1
        return ns
