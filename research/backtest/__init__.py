"""backtest — Event-driven backtesting engine for Kronos.

Provides a strictly chronological event bus, realistic fill simulation
via the C++ order book kernel, Almgren-Chriss transaction cost modelling,
and walk-forward deployment gates.
"""

from research.backtest.event_bus import (
    EventBus,
    FillEvent,
    FutureLeakError,
    MarketDataEvent,
    OrderEvent,
    PositionUpdateEvent,
    RiskCheckEvent,
    SignalEvent,
)
from research.backtest.fill_simulator import BookSnapshot, FillSimulator
from research.backtest.transaction_costs import TransactionCostModel
from research.backtest.backtest_result import (
    BacktestMetrics,
    BacktestResult,
    OverfittingWarning,
)
from research.backtest.backtest_engine import BacktestEngine
from research.backtest.walk_forward_runner import (
    DeploymentGateError,
    WalkForwardRunner,
)

__all__ = [
    # Event bus
    "EventBus",
    "FutureLeakError",
    "MarketDataEvent",
    "SignalEvent",
    "OrderEvent",
    "FillEvent",
    "PositionUpdateEvent",
    "RiskCheckEvent",
    # Fill simulation
    "FillSimulator",
    "BookSnapshot",
    # Transaction costs
    "TransactionCostModel",
    # Results
    "BacktestResult",
    "BacktestMetrics",
    "OverfittingWarning",
    # Engine
    "BacktestEngine",
    # Walk-forward
    "WalkForwardRunner",
    "DeploymentGateError",
]
