"""
test_walk_forward.py -- Tests for walk-forward validation runner.

Verifies:
  1. DeploymentGateError is raised for failing strategies.
  2. Fold boundaries have correct embargo gaps.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from research.backtest.backtest_result import BacktestMetrics, BacktestResult
from research.backtest.walk_forward_runner import (
    DeploymentGateError,
    WalkForwardRunner,
)
from research.kronos_py.ml.purged_walk_forward import PurgedWalkForwardCV


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_result(
    sharpe: float = 1.5,
    max_dd_pct: float = -10.0,
    ann_ret: float = 15.0,
) -> BacktestResult:
    """Create a minimal BacktestResult with given metrics."""
    return BacktestResult(
        equity_curve=pd.Series([100, 105, 110], dtype=np.int64),
        fills=pd.DataFrame(),
        positions=pd.DataFrame(),
        metrics=BacktestMetrics(
            sharpe_ratio=sharpe,
            calmar_ratio=ann_ret / abs(max_dd_pct) if max_dd_pct != 0 else 0,
            information_ratio=sharpe,
            max_drawdown_pct=max_dd_pct,
            annualized_return_pct=ann_ret,
            hit_rate=0.55,
            turnover_annual=2.0,
            total_transaction_costs=1000,
        ),
    )


# ---------------------------------------------------------------------------
# Test: DeploymentGateError raised for failing strategies
# ---------------------------------------------------------------------------

class TestDeploymentGate:
    """Verify DeploymentGateError is raised for strategies that fail criteria."""

    def test_low_sharpe_raises(self):
        """OOS Sharpe < 1.2 must trigger DeploymentGateError."""
        runner = WalkForwardRunner(n_folds=4, embargo_days=3, min_train_size=10)

        # Manually inject results with low Sharpe.
        runner._fold_results = [
            _make_result(sharpe=0.8),
            _make_result(sharpe=0.9),
            _make_result(sharpe=1.0),
            _make_result(sharpe=0.7),
        ]

        with pytest.raises(DeploymentGateError) as exc_info:
            runner.check_deployment_gate()

        assert any("Sharpe" in r for r in exc_info.value.reasons)

    def test_too_many_negative_folds_raises(self):
        """More than 2 folds with negative Sharpe must trigger error."""
        runner = WalkForwardRunner(n_folds=8, embargo_days=3, min_train_size=10)

        results = [_make_result(sharpe=2.0)] * 5  # 5 good folds
        results += [_make_result(sharpe=-0.5)] * 3  # 3 negative folds
        runner._fold_results = results

        with pytest.raises(DeploymentGateError) as exc_info:
            runner.check_deployment_gate()

        assert any("negative Sharpe" in r for r in exc_info.value.reasons)

    def test_excessive_drawdown_raises(self):
        """Any fold with max DD > 25% must trigger error."""
        runner = WalkForwardRunner(n_folds=4, embargo_days=3, min_train_size=10)

        runner._fold_results = [
            _make_result(sharpe=2.0, max_dd_pct=-10.0),
            _make_result(sharpe=2.0, max_dd_pct=-30.0),  # exceeds 25%
            _make_result(sharpe=2.0, max_dd_pct=-5.0),
            _make_result(sharpe=2.0, max_dd_pct=-15.0),
        ]

        with pytest.raises(DeploymentGateError) as exc_info:
            runner.check_deployment_gate()

        assert any("drawdown" in r.lower() for r in exc_info.value.reasons)

    def test_passing_strategy_does_not_raise(self):
        """A strategy meeting all criteria should pass without error."""
        runner = WalkForwardRunner(n_folds=8, embargo_days=3, min_train_size=10)

        runner._fold_results = [
            _make_result(sharpe=2.0, max_dd_pct=-12.0),
            _make_result(sharpe=1.8, max_dd_pct=-10.0),
            _make_result(sharpe=2.2, max_dd_pct=-8.0),
            _make_result(sharpe=1.5, max_dd_pct=-15.0),
            _make_result(sharpe=1.9, max_dd_pct=-11.0),
            _make_result(sharpe=1.7, max_dd_pct=-9.0),
            _make_result(sharpe=-0.1, max_dd_pct=-20.0),  # 1 negative ok
            _make_result(sharpe=-0.2, max_dd_pct=-18.0),  # 2 negatives ok
        ]

        # Should not raise.
        runner.check_deployment_gate()

    def test_multiple_failures_all_reported(self):
        """All failing conditions should be reported in the error."""
        runner = WalkForwardRunner(n_folds=4, embargo_days=3, min_train_size=10)

        runner._fold_results = [
            _make_result(sharpe=-0.5, max_dd_pct=-30.0),
            _make_result(sharpe=-0.3, max_dd_pct=-35.0),
            _make_result(sharpe=-0.1, max_dd_pct=-40.0),
            _make_result(sharpe=0.5, max_dd_pct=-10.0),
        ]

        with pytest.raises(DeploymentGateError) as exc_info:
            runner.check_deployment_gate()

        # Should report multiple reasons.
        assert len(exc_info.value.reasons) >= 2


# ---------------------------------------------------------------------------
# Test: Fold boundaries have correct embargo gaps
# ---------------------------------------------------------------------------

class TestEmbargoGaps:
    """Verify that PurgedWalkForwardCV produces correct embargo gaps."""

    def test_embargo_gap_between_train_and_test(self):
        """There must be an embargo gap of at least embargo_days between
        the end of training and the start of testing."""
        cv = PurgedWalkForwardCV(n_folds=3, embargo_days=5, min_train_size=50)
        data = np.zeros((200, 1))  # dummy data

        for train_idx, test_idx in cv.split(data):
            train_end = train_idx[-1]
            test_start = test_idx[0]
            gap = test_start - train_end

            assert gap >= 5, (
                f"Embargo gap = {gap} < embargo_days = 5. "
                f"train_end={train_end}, test_start={test_start}"
            )

    def test_no_overlap_between_train_and_test(self):
        """Train and test indices must not overlap."""
        cv = PurgedWalkForwardCV(n_folds=5, embargo_days=5, min_train_size=100)
        data = np.zeros((800, 1))

        for train_idx, test_idx in cv.split(data):
            overlap = set(train_idx) & set(test_idx)
            assert len(overlap) == 0, (
                f"Train and test indices overlap: {overlap}"
            )

    def test_embargo_days_must_be_positive(self):
        """PurgedWalkForwardCV must reject embargo_days < 1."""
        with pytest.raises(ValueError, match="embargo_days"):
            PurgedWalkForwardCV(n_folds=3, embargo_days=0)

    def test_expanding_window(self):
        """Training windows should be expanding across folds."""
        cv = PurgedWalkForwardCV(n_folds=4, embargo_days=5, min_train_size=50)
        data = np.zeros((500, 1))

        train_sizes = []
        for train_idx, test_idx in cv.split(data):
            train_sizes.append(len(train_idx))

        # Each subsequent training set should be at least as large.
        for i in range(1, len(train_sizes)):
            assert train_sizes[i] >= train_sizes[i - 1], (
                f"Training window not expanding: fold {i} has "
                f"{train_sizes[i]} < fold {i - 1} has {train_sizes[i - 1]}"
            )

    def test_walk_forward_runner_uses_cv(self):
        """WalkForwardRunner should use PurgedWalkForwardCV internally."""
        runner = WalkForwardRunner(
            n_folds=5, embargo_days=10, min_train_size=100
        )
        assert isinstance(runner.cv, PurgedWalkForwardCV)
        assert runner.cv.n_folds == 5
        assert runner.cv.embargo_days == 10
        assert runner.cv.min_train_size == 100
