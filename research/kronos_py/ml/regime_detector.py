"""
regime_detector.py — HMM-based market regime detector.

3 states: LOW_VOL, HIGH_VOL, CRISIS.
Features: 21-day realized volatility, volume imbalance, cross-sectional
correlation.

Uses hmmlearn for Gaussian HMM.  Writes current regime to Redis key
'kronos:regime:current' in production.  Skips Redis when KRONOS_ENV=test.
"""

from __future__ import annotations

import logging
import os
from enum import IntEnum
from typing import Any

import numpy as np
import pandas as pd
from hmmlearn.hmm import GaussianHMM

logger = logging.getLogger(__name__)

# Redis key for publishing the current regime.
REDIS_REGIME_KEY = "kronos:regime:current"


class Regime(IntEnum):
    """Market regime states, sorted by ascending volatility."""

    LOW_VOL = 0
    HIGH_VOL = 1
    CRISIS = 2


class RegimeDetector:
    """HMM-based market regime detector.

    Fits a 3-state Gaussian HMM to historical feature data and predicts
    the current regime.  States are automatically sorted by the mean of
    the realized volatility feature (ascending) so that state 0 always
    corresponds to LOW_VOL and state 2 to CRISIS.

    Features
    --------
    The feature matrix (n_samples × 3) must contain:
      0. **realized_vol**: 21-day realized volatility (annualized).
      1. **volume_imbalance**: (buy_vol - sell_vol) / total_vol.
      2. **cross_corr**: average pairwise cross-sectional correlation.

    Parameters
    ----------
    n_states : int
        Number of HMM states.  Fixed at 3.
    covariance_type : str
        Covariance type for GaussianHMM.  Default: ``"full"``.
    n_iter : int
        Maximum EM iterations.  Default: 200.
    random_state : int
        Seed for reproducibility.  Default: 42.
    redis_url : str
        Redis connection URL.  Default: ``"redis://localhost:6379/0"``.

    Notes
    -----
    Redis writes are **completely disabled** when the environment variable
    ``KRONOS_ENV`` is set to ``"test"``.  This allows tests to run without
    a Redis instance.
    """

    def __init__(
        self,
        n_states: int = 3,
        covariance_type: str = "full",
        n_iter: int = 200,
        random_state: int = 42,
        redis_url: str = "redis://localhost:6379/0",
    ):
        self.n_states = n_states
        self.covariance_type = covariance_type
        self.n_iter = n_iter
        self.random_state = random_state
        self.redis_url = redis_url

        self._model: GaussianHMM | None = None
        self._state_map: dict[int, Regime] | None = None
        self._is_test_mode = os.environ.get("KRONOS_ENV", "").lower() == "test"

    @property
    def is_fitted(self) -> bool:
        """Whether the HMM has been fitted."""
        return self._model is not None and self._state_map is not None

    def fit(self, historical_data: np.ndarray | pd.DataFrame) -> RegimeDetector:
        """Fit the HMM on historical feature data.

        Args:
            historical_data: (n_samples, 3) array with columns
                [realized_vol, volume_imbalance, cross_corr].

        Returns:
            self, for method chaining.
        """
        if isinstance(historical_data, pd.DataFrame):
            X = historical_data.values.astype(np.float64)
        else:
            X = np.asarray(historical_data, dtype=np.float64)

        if X.ndim != 2 or X.shape[1] != 3:
            raise ValueError(
                f"Expected (n_samples, 3) feature matrix, got shape {X.shape}."
            )

        # Remove rows with NaN.
        mask = ~np.any(np.isnan(X), axis=1)
        X_clean = X[mask]

        if len(X_clean) < self.n_states * 10:
            raise ValueError(
                f"Insufficient data: {len(X_clean)} clean samples, "
                f"need at least {self.n_states * 10}."
            )

        model = GaussianHMM(
            n_components=self.n_states,
            covariance_type=self.covariance_type,
            n_iter=self.n_iter,
            random_state=self.random_state,
        )
        model.fit(X_clean)
        self._model = model

        # ── Sort states by mean realized volatility (column 0) ──
        # This ensures state 0 = LOW_VOL, state 1 = HIGH_VOL, state 2 = CRISIS.
        vol_means = model.means_[:, 0]
        sorted_indices = np.argsort(vol_means)

        self._state_map = {}
        for rank, original_idx in enumerate(sorted_indices):
            self._state_map[original_idx] = Regime(rank)

        logger.info(
            "RegimeDetector fitted: %d samples, states mapped by vol: %s",
            len(X_clean),
            {v.name: f"mean_vol={vol_means[k]:.4f}" for k, v in self._state_map.items()},
        )

        return self

    def predict(self, current_features: np.ndarray | pd.DataFrame) -> Regime:
        """Predict the current market regime.

        Args:
            current_features: (1, 3) or (n, 3) feature array.
                If multiple rows, uses the last row for the current regime.

        Returns:
            Regime enum value.

        Side Effects:
            Writes the regime name to Redis key ``kronos:regime:current``
            unless ``KRONOS_ENV=test``.
        """
        if not self.is_fitted:
            raise RuntimeError(
                "RegimeDetector has not been fitted. Call fit() first."
            )

        if isinstance(current_features, pd.DataFrame):
            X = current_features.values.astype(np.float64)
        else:
            X = np.asarray(current_features, dtype=np.float64)

        if X.ndim == 1:
            X = X.reshape(1, -1)

        if X.shape[1] != 3:
            raise ValueError(
                f"Expected 3 features, got {X.shape[1]}."
            )

        raw_states = self._model.predict(X)
        current_raw = raw_states[-1]
        regime = self._state_map[current_raw]

        # Publish to Redis (unless test mode).
        self._publish_regime(regime)

        return regime

    def predict_proba(
        self, current_features: np.ndarray | pd.DataFrame
    ) -> dict[Regime, float]:
        """Predict regime probabilities for the current observation.

        Args:
            current_features: (1, 3) or (n, 3) feature array.

        Returns:
            Dict mapping each Regime to its posterior probability.
        """
        if not self.is_fitted:
            raise RuntimeError(
                "RegimeDetector has not been fitted. Call fit() first."
            )

        if isinstance(current_features, pd.DataFrame):
            X = current_features.values.astype(np.float64)
        else:
            X = np.asarray(current_features, dtype=np.float64)

        if X.ndim == 1:
            X = X.reshape(1, -1)

        posteriors = self._model.predict_proba(X)
        last_posterior = posteriors[-1]

        return {
            self._state_map[i]: float(last_posterior[i])
            for i in range(self.n_states)
        }

    @property
    def transition_matrix(self) -> np.ndarray | None:
        """Return the transition probability matrix (sorted by regime).

        Returns:
            (n_states, n_states) array where entry [i, j] is the
            probability of transitioning from regime i to regime j.
            Returns None if not fitted.
        """
        if not self.is_fitted:
            return None

        raw_transmat = self._model.transmat_
        # Re-order rows and columns to match our sorted regime mapping.
        sorted_raw_indices = sorted(self._state_map.keys(), key=lambda k: self._state_map[k])
        n = self.n_states
        reordered = np.empty((n, n), dtype=np.float64)
        for i, ri in enumerate(sorted_raw_indices):
            for j, rj in enumerate(sorted_raw_indices):
                reordered[i, j] = raw_transmat[ri, rj]

        return reordered

    def _publish_regime(self, regime: Regime) -> None:
        """Write current regime to Redis.

        Completely skipped when KRONOS_ENV=test.
        """
        if self._is_test_mode:
            logger.debug(
                "Test mode: skipping Redis write for regime=%s", regime.name
            )
            return

        try:
            import redis

            client = redis.Redis.from_url(self.redis_url)
            client.set(REDIS_REGIME_KEY, regime.name)
            logger.info("Published regime=%s to Redis key=%s", regime.name, REDIS_REGIME_KEY)
        except ImportError:
            logger.warning("redis-py not installed; skipping regime publish.")
        except Exception as exc:
            logger.error("Failed to publish regime to Redis: %s", exc)

    def __repr__(self) -> str:
        fitted = "fitted" if self.is_fitted else "not fitted"
        return (
            f"RegimeDetector(n_states={self.n_states}, "
            f"covariance_type='{self.covariance_type}', {fitted})"
        )
