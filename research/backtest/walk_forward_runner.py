"""
walk_forward_runner.py -- Walk-forward validation with deployment gates.

Uses PurgedWalkForwardCV from research/kronos_py/ml/ to split data
into non-overlapping train/test folds with embargo gaps.  Runs a full
backtest on each fold and enforces deployment gates on the aggregate
out-of-sample results.

Deployment gates (any violation raises DeploymentGateError):
  - Out-of-sample Sharpe < 1.2
  - More than 2 of 8 folds have negative Sharpe
  - Any fold's max drawdown exceeds 25%
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np
import pandas as pd

from research.backtest.backtest_result import BacktestMetrics, BacktestResult
from research.kronos_py.ml.purged_walk_forward import PurgedWalkForwardCV

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

class DeploymentGateError(Exception):
    """Raised when a strategy fails walk-forward deployment criteria.

    This is a HARD gate.  A strategy that fails these criteria CANNOT
    be deployed to live trading under any circumstances.
    """

    def __init__(self, reasons: list[str]):
        msg = (
            "Strategy failed walk-forward deployment gate. Reasons:\n"
            + "\n".join(f"  - {r}" for r in reasons)
        )
        super().__init__(msg)
        self.reasons = reasons


# ---------------------------------------------------------------------------
# WalkForwardRunner
# ---------------------------------------------------------------------------

class WalkForwardRunner:
    """Walk-forward validation runner with deployment gates.

    Parameters
    ----------
    n_folds : int
        Number of walk-forward folds.  Default: 8.
    embargo_days : int
        Embargo gap between train/test sets (days).  Default: 5.
    min_train_size : int
        Minimum training set size (observations).  Default: 504 (~2 years).
    min_oos_sharpe : float
        Minimum aggregate out-of-sample Sharpe ratio.  Default: 1.2.
    max_negative_folds : int
        Maximum number of folds allowed to have negative Sharpe.  Default: 2.
    max_fold_drawdown_pct : float
        Maximum drawdown percentage allowed in any single fold.  Default: 25.0.
    """

    def __init__(
        self,
        n_folds: int = 8,
        embargo_days: int = 5,
        min_train_size: int = 504,
        min_oos_sharpe: float = 1.2,
        max_negative_folds: int = 2,
        max_fold_drawdown_pct: float = 25.0,
    ) -> None:
        self.n_folds = n_folds
        self.embargo_days = embargo_days
        self.min_train_size = min_train_size
        self.min_oos_sharpe = min_oos_sharpe
        self.max_negative_folds = max_negative_folds
        self.max_fold_drawdown_pct = max_fold_drawdown_pct

        self._cv = PurgedWalkForwardCV(
            n_folds=n_folds,
            embargo_days=embargo_days,
            min_train_size=min_train_size,
        )

        self._fold_results: list[BacktestResult] = []

    @property
    def cv(self) -> PurgedWalkForwardCV:
        """The underlying PurgedWalkForwardCV splitter."""
        return self._cv

    def run_all_folds(
        self,
        backtest_runner: callable,
        data: np.ndarray | pd.DataFrame,
        dates: pd.Series | np.ndarray | None = None,
    ) -> list[BacktestResult]:
        """Run a backtest on each walk-forward fold.

        Args:
            backtest_runner: Callable(train_indices, test_indices) -> BacktestResult.
                The caller is responsible for:
                  - Fitting the strategy on train data.
                  - Running the backtest on test data.
                  - Returning a BacktestResult.
            data:  Feature matrix or tick DataFrame (used for splitting).
            dates: Optional date array aligned with data rows.

        Returns:
            List of BacktestResult instances, one per fold.
        """
        self._fold_results = []

        for fold_idx, (train_idx, test_idx) in enumerate(self._cv.split(data)):
            logger.info(
                "Walk-forward fold %d/%d: train=%d, test=%d, "
                "embargo=%d days",
                fold_idx + 1,
                self.n_folds,
                len(train_idx),
                len(test_idx),
                self.embargo_days,
            )

            result = backtest_runner(train_idx, test_idx)
            self._fold_results.append(result)

            logger.info(
                "Fold %d result: Sharpe=%.3f, MaxDD=%.2f%%",
                fold_idx + 1,
                result.metrics.sharpe_ratio,
                result.metrics.max_drawdown_pct,
            )

        return self._fold_results

    def aggregate_results(self) -> BacktestMetrics:
        """Compute aggregate out-of-sample metrics across all folds.

        Returns:
            BacktestMetrics representing the combined OOS performance.

        Raises:
            ValueError: If no folds have been run.
        """
        if not self._fold_results:
            raise ValueError("No fold results available. Call run_all_folds() first.")

        # Aggregate metrics as averages across folds.
        n = len(self._fold_results)
        sharpes = [r.metrics.sharpe_ratio for r in self._fold_results]
        calmars = [r.metrics.calmar_ratio for r in self._fold_results]
        info_ratios = [r.metrics.information_ratio for r in self._fold_results]
        max_dds = [r.metrics.max_drawdown_pct for r in self._fold_results]
        ann_rets = [r.metrics.annualized_return_pct for r in self._fold_results]
        hit_rates = [r.metrics.hit_rate for r in self._fold_results]
        turnovers = [r.metrics.turnover_annual for r in self._fold_results]
        total_costs = sum(r.metrics.total_transaction_costs for r in self._fold_results)

        return BacktestMetrics(
            sharpe_ratio=float(np.mean(sharpes)),
            calmar_ratio=float(np.mean(calmars)),
            information_ratio=float(np.mean(info_ratios)),
            max_drawdown_pct=float(np.min(max_dds)),  # worst fold
            annualized_return_pct=float(np.mean(ann_rets)),
            hit_rate=float(np.mean(hit_rates)),
            turnover_annual=float(np.mean(turnovers)),
            total_transaction_costs=total_costs,
        )

    def check_deployment_gate(self) -> None:
        """Enforce deployment criteria on walk-forward results.

        Raises
        ------
        DeploymentGateError
            If any of the following conditions are met:
              - Aggregate OOS Sharpe < 1.2
              - More than 2 folds have negative Sharpe
              - Any fold's max drawdown exceeds 25%
        ValueError
            If no folds have been run.
        """
        if not self._fold_results:
            raise ValueError("No fold results available. Call run_all_folds() first.")

        agg = self.aggregate_results()
        reasons: list[str] = []

        # Gate 1: Aggregate OOS Sharpe.
        if agg.sharpe_ratio < self.min_oos_sharpe:
            reasons.append(
                f"Aggregate OOS Sharpe = {agg.sharpe_ratio:.3f} "
                f"< minimum {self.min_oos_sharpe}"
            )

        # Gate 2: Too many negative-Sharpe folds.
        negative_folds = sum(
            1 for r in self._fold_results if r.metrics.sharpe_ratio < 0
        )
        if negative_folds > self.max_negative_folds:
            reasons.append(
                f"{negative_folds} folds have negative Sharpe "
                f"> maximum allowed {self.max_negative_folds}"
            )

        # Gate 3: Any fold with excessive drawdown.
        for i, r in enumerate(self._fold_results):
            # max_drawdown_pct is negative (e.g., -30.0 means 30% DD).
            dd_abs = abs(r.metrics.max_drawdown_pct)
            if dd_abs > self.max_fold_drawdown_pct:
                reasons.append(
                    f"Fold {i + 1} max drawdown = {dd_abs:.1f}% "
                    f"> maximum allowed {self.max_fold_drawdown_pct}%"
                )

        if reasons:
            raise DeploymentGateError(reasons)

        logger.info(
            "Deployment gate PASSED: OOS Sharpe=%.3f, "
            "negative folds=%d/%d, worst DD=%.1f%%",
            agg.sharpe_ratio,
            negative_folds,
            len(self._fold_results),
            abs(agg.max_drawdown_pct),
        )
