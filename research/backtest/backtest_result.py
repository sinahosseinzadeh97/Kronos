"""
backtest_result.py -- BacktestResult and BacktestMetrics for Kronos.

BacktestMetrics.validate() RAISES OverfittingWarning (an exception,
not a warning) if sharpe_ratio > 3.5. This is a mandatory human
review gate -- no strategy with Sharpe > 3.5 can be deployed without
explicit human approval.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


class OverfittingWarning(Exception):
    """Raised when BacktestMetrics indicate likely overfitting.

    This is an EXCEPTION, not a warning. It must be caught and
    explicitly reviewed by a human before the strategy can proceed.
    """

    def __init__(self, sharpe: float):
        super().__init__(
            f"Overfitting gate triggered: Sharpe ratio = {sharpe:.4f} > 3.5. "
            f"This strategy requires mandatory human review before deployment. "
            f"A Sharpe > 3.5 in backtest almost always indicates overfitting, "
            f"data snooping, or unrealistic fill assumptions."
        )
        self.sharpe = sharpe


@dataclass
class BacktestMetrics:
    """Performance metrics computed from a backtest run.

    All ratio/percentage fields are float for human readability.
    total_transaction_costs is int64 (price units x 10^8).

    Attributes
    ----------
    sharpe_ratio : float
        Annualized Sharpe ratio (risk-free rate = 0).
    calmar_ratio : float
        Annualized return / max drawdown.
    information_ratio : float
        Active return / tracking error vs benchmark.
    max_drawdown_pct : float
        Maximum peak-to-trough drawdown as a percentage.
    annualized_return_pct : float
        CAGR as a percentage.
    hit_rate : float
        Fraction of profitable trades.
    turnover_annual : float
        Annualized portfolio turnover.
    total_transaction_costs : int
        Sum of all transaction costs (int64, price units x 10^8).
    """

    sharpe_ratio: float = 0.0
    calmar_ratio: float = 0.0
    information_ratio: float = 0.0
    max_drawdown_pct: float = 0.0
    annualized_return_pct: float = 0.0
    hit_rate: float = 0.0
    turnover_annual: float = 0.0
    total_transaction_costs: int = 0

    def validate(self) -> None:
        """Check for overfitting signals.

        Raises
        ------
        OverfittingWarning
            If sharpe_ratio > 3.5. This is a hard gate -- the strategy
            CANNOT be deployed without explicit human review.
        """
        if self.sharpe_ratio > 3.5:
            raise OverfittingWarning(self.sharpe_ratio)


@dataclass
class BacktestResult:
    """Complete output of a single backtest run.

    Attributes
    ----------
    equity_curve : pd.Series
        Timestamp_ns index (int), int64 equity values (price units x 10^8).
    fills : pd.DataFrame
        All FillEvents as rows.
    positions : pd.DataFrame
        Position snapshots over time.
    metrics : BacktestMetrics
        Computed performance metrics.
    """

    equity_curve: pd.Series
    fills: pd.DataFrame
    positions: pd.DataFrame
    metrics: BacktestMetrics

    @staticmethod
    def compute_metrics(
        equity_curve: pd.Series,
        fills: pd.DataFrame,
        initial_capital: int,
        total_transaction_costs: int = 0,
    ) -> BacktestMetrics:
        """Compute BacktestMetrics from an equity curve and fill log.

        Args:
            equity_curve:           pd.Series with int64 equity values.
            fills:                  pd.DataFrame of fills.
            initial_capital:        Starting capital (int64).
            total_transaction_costs: Sum of all costs (int64).

        Returns:
            BacktestMetrics with all fields populated.
        """
        if equity_curve.empty or len(equity_curve) < 2:
            return BacktestMetrics(total_transaction_costs=total_transaction_costs)

        # Convert to float for ratio calculations.
        eq = equity_curve.values.astype(np.float64)

        # Daily returns (assuming daily snapshots).
        returns = np.diff(eq) / eq[:-1]
        returns = returns[np.isfinite(returns)]

        if len(returns) == 0:
            return BacktestMetrics(total_transaction_costs=total_transaction_costs)

        # Sharpe ratio (annualized, rf=0).
        mean_ret = np.mean(returns)
        std_ret = np.std(returns, ddof=1) if len(returns) > 1 else 1e-10
        sharpe = (mean_ret / std_ret * np.sqrt(252)) if std_ret > 1e-15 else 0.0

        # Max drawdown.
        cummax = np.maximum.accumulate(eq)
        drawdowns = (eq - cummax) / np.where(cummax > 0, cummax, 1)
        max_dd_pct = float(np.min(drawdowns)) * 100  # negative

        # Annualized return.
        total_return = eq[-1] / eq[0] if eq[0] != 0 else 1.0
        n_years = len(eq) / 252 if len(eq) > 0 else 1.0
        ann_return = ((total_return ** (1 / n_years)) - 1) * 100 if n_years > 0 else 0.0

        # Calmar ratio.
        calmar = ann_return / abs(max_dd_pct) if abs(max_dd_pct) > 1e-10 else 0.0

        # Hit rate from fills.
        hit_rate = 0.0
        if not fills.empty and "fill_price" in fills.columns and len(fills) > 1:
            # Approximate: count fills where PnL > 0
            # (round-trip matching is deferred to full implementation)
            hit_rate = 0.5  # placeholder until round-trip matching

        # Turnover (approximate from fill volume).
        turnover = 0.0
        if not fills.empty and "fill_qty" in fills.columns:
            total_volume = int(fills["fill_qty"].sum())
            avg_equity = int(np.mean(eq))
            if avg_equity > 0 and n_years > 0:
                turnover = (total_volume / avg_equity) / n_years

        return BacktestMetrics(
            sharpe_ratio=float(sharpe),
            calmar_ratio=float(calmar),
            information_ratio=float(sharpe),  # benchmark = 0 for now
            max_drawdown_pct=float(max_dd_pct),
            annualized_return_pct=float(ann_return),
            hit_rate=float(hit_rate),
            turnover_annual=float(turnover),
            total_transaction_costs=total_transaction_costs,
        )
