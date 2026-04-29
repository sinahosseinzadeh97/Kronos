"""
test_triple_barrier.py — Tests for triple barrier labeling.

Verifies label distribution, TP/SL symmetry, and edge cases.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from research.kronos_py.ml.triple_barrier import TripleBarrierLabeler


@pytest.fixture
def labeler():
    return TripleBarrierLabeler(take_profit_bps=50, stop_loss_bps=50, holding_period=21)


class TestLabelValues:
    """Labels must be in {-1, 0, 1, NaN}."""

    def test_labels_in_valid_set(self, labeler):
        np.random.seed(42)
        rets = pd.Series(np.random.normal(0, 0.005, 200))
        labels = labeler.label(rets)
        valid = {-1.0, 0.0, 1.0}
        actual = set(labels.dropna().unique())
        assert actual.issubset(valid), f"Invalid labels: {actual - valid}"


class TestLabelDistribution:
    """Sanity: labels shouldn't all be the same value."""

    def test_not_all_same(self, labeler):
        np.random.seed(42)
        rets = pd.Series(np.random.normal(0, 0.01, 500))
        labels = labeler.label(rets).dropna()
        assert len(labels.unique()) > 1, "All labels identical — degenerate"

    def test_has_all_three_labels(self):
        """With mixed volatility, all three labels should appear."""
        # Use wide barriers + short holding to force some time-expiry.
        labeler = TripleBarrierLabeler(
            take_profit_bps=200, stop_loss_bps=200, holding_period=3
        )
        np.random.seed(42)
        # Mix of calm and volatile periods to generate all 3 label types.
        calm = np.random.normal(0, 0.001, 500)
        volatile = np.random.normal(0, 0.05, 500)
        rets = pd.Series(np.concatenate([calm, volatile]))
        labels = labeler.label(rets).dropna()
        unique = set(labels.unique())
        assert -1.0 in unique, "Missing stop-loss labels"
        assert 1.0 in unique, "Missing take-profit labels"
        assert 0.0 in unique, "Missing time-expiry labels"


class TestTPSLSymmetry:
    """Symmetric TP/SL barriers should produce roughly balanced +1/-1 labels."""

    def test_symmetric_balance(self):
        labeler = TripleBarrierLabeler(take_profit_bps=30, stop_loss_bps=30, holding_period=15)
        np.random.seed(42)
        # Zero-mean returns → should be roughly balanced.
        rets = pd.Series(np.random.normal(0, 0.005, 2000))
        labels = labeler.label(rets).dropna()
        tp_count = (labels == 1).sum()
        sl_count = (labels == -1).sum()
        total = tp_count + sl_count
        if total > 10:
            ratio = tp_count / total
            assert 0.3 < ratio < 0.7, (
                f"TP/SL ratio {ratio:.2f} too skewed for symmetric barriers"
            )


class TestEdgeCases:
    """Edge case handling."""

    def test_empty_returns(self, labeler):
        labels = labeler.label(pd.Series(dtype=np.float64))
        assert len(labels) == 0

    def test_trailing_nan(self, labeler):
        """Last holding_period entries should be NaN."""
        rets = pd.Series(np.zeros(50))
        labels = labeler.label(rets)
        # At least the very last entry should be NaN.
        assert pd.isna(labels.iloc[-1])

    def test_invalid_params(self):
        with pytest.raises(ValueError):
            TripleBarrierLabeler(take_profit_bps=0)
        with pytest.raises(ValueError):
            TripleBarrierLabeler(stop_loss_bps=-10)
        with pytest.raises(ValueError):
            TripleBarrierLabeler(holding_period=0)
