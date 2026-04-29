"""
test_purged_cv.py — Tests for purged walk-forward cross-validation.

Verifies no data leakage across fold boundaries, embargo gap enforcement,
and expanding train window behavior.
"""

from __future__ import annotations

import numpy as np
import pytest

from research.kronos_py.ml.purged_walk_forward import PurgedWalkForwardCV


@pytest.fixture
def cv():
    return PurgedWalkForwardCV(n_folds=3, embargo_days=5, min_train_size=100)


class TestNoDataLeakage:
    """Core invariant: train and test indices must never overlap."""

    def test_no_overlap(self, cv):
        X = np.random.randn(500, 5)
        for train_idx, test_idx in cv.split(X):
            overlap = set(train_idx) & set(test_idx)
            assert len(overlap) == 0, f"Overlap detected: {overlap}"

    def test_embargo_gap(self, cv):
        """Embargo gap between train end and test start must be >= embargo_days."""
        X = np.random.randn(500, 5)
        for train_idx, test_idx in cv.split(X):
            train_end = train_idx[-1]
            test_start = test_idx[0]
            gap = test_start - train_end - 1
            assert gap >= cv.embargo_days, (
                f"Embargo gap {gap} < {cv.embargo_days}"
            )


class TestExpandingWindow:
    """Train window must expand across folds."""

    def test_train_grows(self, cv):
        X = np.random.randn(500, 5)
        train_sizes = [len(t) for t, _ in cv.split(X)]
        for i in range(1, len(train_sizes)):
            assert train_sizes[i] > train_sizes[i - 1], (
                f"Train not expanding: fold {i} has {train_sizes[i]} "
                f"<= fold {i-1} has {train_sizes[i-1]}"
            )


class TestEmbargoConstraint:
    """embargo_days < 1 must raise ValueError."""

    def test_embargo_zero_raises(self):
        with pytest.raises(ValueError, match="embargo_days must be >= 1"):
            PurgedWalkForwardCV(embargo_days=0)

    def test_embargo_negative_raises(self):
        with pytest.raises(ValueError, match="embargo_days must be >= 1"):
            PurgedWalkForwardCV(embargo_days=-1)


class TestSklearnCompat:
    """Verify sklearn cross-validator API."""

    def test_get_n_splits(self, cv):
        assert cv.get_n_splits() == 3

    def test_yields_numpy_arrays(self, cv):
        X = np.random.randn(500, 5)
        for train_idx, test_idx in cv.split(X):
            assert isinstance(train_idx, np.ndarray)
            assert isinstance(test_idx, np.ndarray)

    def test_indices_sorted(self, cv):
        X = np.random.randn(500, 5)
        for train_idx, test_idx in cv.split(X):
            np.testing.assert_array_equal(train_idx, np.sort(train_idx))
            np.testing.assert_array_equal(test_idx, np.sort(test_idx))


class TestEdgeCases:
    """Edge case handling."""

    def test_too_small_dataset(self):
        cv = PurgedWalkForwardCV(n_folds=3, embargo_days=5, min_train_size=100)
        X = np.random.randn(50, 5)
        with pytest.raises(ValueError, match="too small"):
            list(cv.split(X))

    def test_min_train_respected(self, cv):
        X = np.random.randn(500, 5)
        for train_idx, _ in cv.split(X):
            assert len(train_idx) >= cv.min_train_size
