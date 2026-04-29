"""
purged_walk_forward.py — Purged walk-forward cross-validation for financial ML.

Implements expanding-window walk-forward CV with an embargo gap between
train and test sets to prevent data leakage from overlapping return horizons.

Compatible with the sklearn cross-validator API (split/get_n_splits).
"""

from __future__ import annotations

from typing import Iterator

import numpy as np
import pandas as pd


class PurgedWalkForwardCV:
    """Purged walk-forward cross-validation splitter.

    Produces non-overlapping (train, test) index pairs with an expanding
    training window and a configurable embargo gap between training and
    test boundaries.

    Diagram (3 folds, embargo = E)::

        Fold 1: [====TRAIN====]..E..[=TEST=]..............
        Fold 2: [========TRAIN========]..E..[=TEST=]......
        Fold 3: [============TRAIN============]..E..[=TEST=]

    Parameters
    ----------
    n_folds : int
        Number of test folds.  Must be ≥ 2.
    embargo_days : int
        Number of trading days to exclude between the end of training
        and the start of testing.  **Must be ≥ 1** (hard constraint).
        Default: 5.
    min_train_size : int
        Minimum number of observations in the training set.
        Default: 504 (≈ 2 years of trading days).

    Raises
    ------
    ValueError
        If ``embargo_days < 1`` or ``n_folds < 2``.
    """

    def __init__(
        self,
        n_folds: int = 5,
        embargo_days: int = 5,
        min_train_size: int = 504,
    ):
        if embargo_days < 1:
            raise ValueError(
                f"embargo_days must be >= 1, got {embargo_days}. "
                f"An embargo gap is required to prevent information leakage "
                f"from overlapping return horizons."
            )
        if n_folds < 2:
            raise ValueError(
                f"n_folds must be >= 2, got {n_folds}."
            )
        if min_train_size < 1:
            raise ValueError(
                f"min_train_size must be >= 1, got {min_train_size}."
            )

        self.n_folds = n_folds
        self.embargo_days = embargo_days
        self.min_train_size = min_train_size

    def split(
        self,
        X: np.ndarray | pd.DataFrame,
        y: np.ndarray | pd.Series | None = None,
        groups: np.ndarray | pd.Series | None = None,
    ) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        """Generate (train_indices, test_indices) pairs.

        The training window expands with each fold.  An embargo gap of
        ``embargo_days`` observations is enforced between the last
        training sample and the first test sample.

        Args:
            X:      Feature matrix (used only for its length).
            y:      Ignored (present for sklearn API compatibility).
            groups: Ignored.

        Yields:
            Tuples of (train_indices, test_indices) as numpy int arrays.

        Raises:
            ValueError: If the dataset is too small for the requested
                configuration (min_train_size + embargo + at least 1
                test sample per fold).
        """
        n_samples = len(X)

        # Determine test fold size.
        # Reserve min_train_size + embargo for the first fold.
        available_for_test = n_samples - self.min_train_size - self.embargo_days
        if available_for_test <= 0:
            raise ValueError(
                f"Dataset too small: {n_samples} samples, but need at least "
                f"{self.min_train_size + self.embargo_days + 1} "
                f"(min_train_size={self.min_train_size} + "
                f"embargo={self.embargo_days} + 1 test sample)."
            )

        test_fold_size = available_for_test // self.n_folds
        if test_fold_size < 1:
            raise ValueError(
                f"Test fold size would be 0.  Reduce n_folds or increase "
                f"dataset size.  n_samples={n_samples}, n_folds={self.n_folds}, "
                f"min_train_size={self.min_train_size}, embargo={self.embargo_days}."
            )

        indices = np.arange(n_samples)

        for fold_idx in range(self.n_folds):
            # Test window: fixed-size sliding window.
            test_start = (
                self.min_train_size
                + self.embargo_days
                + fold_idx * test_fold_size
            )
            test_end = test_start + test_fold_size

            if test_end > n_samples:
                break  # No more complete folds.

            # Training window: expanding from 0 to (test_start - embargo).
            train_end = test_start - self.embargo_days

            if train_end < self.min_train_size:
                continue  # Skip if training set too small.

            train_idx = indices[:train_end]
            test_idx = indices[test_start:test_end]

            yield train_idx, test_idx

    def get_n_splits(
        self,
        X: np.ndarray | pd.DataFrame | None = None,
        y: np.ndarray | pd.Series | None = None,
        groups: np.ndarray | pd.Series | None = None,
    ) -> int:
        """Return the number of splitting iterations.

        Returns:
            Number of folds that will be yielded by ``split()``.
        """
        return self.n_folds

    def __repr__(self) -> str:
        return (
            f"PurgedWalkForwardCV(n_folds={self.n_folds}, "
            f"embargo_days={self.embargo_days}, "
            f"min_train_size={self.min_train_size})"
        )
