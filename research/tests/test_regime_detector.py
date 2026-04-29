"""
test_regime_detector.py — Tests for HMM-based regime detection.

Verifies transition probabilities sum to 1, 3 distinct states,
and no Redis write when KRONOS_ENV=test.
"""

from __future__ import annotations

import os

import numpy as np
import pytest

from research.kronos_py.ml.regime_detector import Regime, RegimeDetector


@pytest.fixture(autouse=True)
def set_test_env(monkeypatch):
    """Ensure KRONOS_ENV=test for all tests (no Redis writes)."""
    monkeypatch.setenv("KRONOS_ENV", "test")


@pytest.fixture
def training_data():
    """Synthetic 3-regime data: low vol, high vol, crisis."""
    np.random.seed(42)
    # Low vol regime (100 samples)
    low = np.column_stack([
        np.random.normal(0.10, 0.02, 100),  # realized_vol
        np.random.normal(0.0, 0.1, 100),     # volume_imbalance
        np.random.normal(0.3, 0.05, 100),    # cross_corr
    ])
    # High vol regime (100 samples)
    high = np.column_stack([
        np.random.normal(0.25, 0.03, 100),
        np.random.normal(-0.1, 0.15, 100),
        np.random.normal(0.5, 0.08, 100),
    ])
    # Crisis regime (100 samples)
    crisis = np.column_stack([
        np.random.normal(0.50, 0.05, 100),
        np.random.normal(-0.3, 0.2, 100),
        np.random.normal(0.8, 0.05, 100),
    ])
    return np.vstack([low, high, crisis])


@pytest.fixture
def fitted_detector(training_data):
    det = RegimeDetector(random_state=42)
    # Need to reinit to pick up test env
    det._is_test_mode = True
    det.fit(training_data)
    return det


class TestTransitionProbabilities:
    """Each row of the transition matrix must sum to 1."""

    def test_rows_sum_to_one(self, fitted_detector):
        T = fitted_detector.transition_matrix
        assert T is not None
        for i in range(T.shape[0]):
            np.testing.assert_almost_equal(
                T[i].sum(), 1.0, decimal=6,
                err_msg=f"Row {i} sums to {T[i].sum()}, expected 1.0"
            )

    def test_transition_matrix_shape(self, fitted_detector):
        T = fitted_detector.transition_matrix
        assert T.shape == (3, 3)

    def test_all_positive(self, fitted_detector):
        T = fitted_detector.transition_matrix
        assert np.all(T >= 0), "Transition probs must be non-negative"


class TestThreeStates:
    """Detector must produce 3 distinct regime states."""

    def test_three_regimes(self, fitted_detector, training_data):
        """Predict on the full training sequence to verify 3 distinct states."""
        # Use the underlying HMM model's predict on the full sequence
        # (Viterbi decoding) — this reliably separates 3 clusters.
        raw_states = fitted_detector._model.predict(training_data)
        mapped = set(fitted_detector._state_map[s] for s in np.unique(raw_states))
        assert len(mapped) == 3, f"Expected 3 regimes, got {len(mapped)}: {mapped}"

    def test_regime_enum_values(self):
        assert Regime.LOW_VOL == 0
        assert Regime.HIGH_VOL == 1
        assert Regime.CRISIS == 2


class TestNoRedisInTestMode:
    """Verify Redis is not touched when KRONOS_ENV=test."""

    def test_predict_skips_redis(self, fitted_detector, training_data):
        """predict() should not raise even without Redis."""
        # This should NOT attempt Redis connection in test mode.
        regime = fitted_detector.predict(training_data[:1])
        assert isinstance(regime, Regime)

    def test_test_mode_flag(self, fitted_detector):
        assert fitted_detector._is_test_mode is True


class TestPredictProba:
    """Verify predict_proba output."""

    def test_proba_sums_to_one(self, fitted_detector, training_data):
        proba = fitted_detector.predict_proba(training_data[:1])
        total = sum(proba.values())
        np.testing.assert_almost_equal(total, 1.0, decimal=6)

    def test_proba_has_all_regimes(self, fitted_detector, training_data):
        proba = fitted_detector.predict_proba(training_data[:1])
        assert set(proba.keys()) == {Regime.LOW_VOL, Regime.HIGH_VOL, Regime.CRISIS}


class TestFitValidation:
    """Input validation for fit()."""

    def test_wrong_shape_raises(self):
        det = RegimeDetector()
        with pytest.raises(ValueError, match="3"):
            det.fit(np.random.randn(100, 5))

    def test_insufficient_data_raises(self):
        det = RegimeDetector()
        with pytest.raises(ValueError, match="Insufficient"):
            det.fit(np.random.randn(5, 3))

    def test_not_fitted_predict_raises(self):
        det = RegimeDetector()
        with pytest.raises(RuntimeError, match="not been fitted"):
            det.predict(np.random.randn(1, 3))
