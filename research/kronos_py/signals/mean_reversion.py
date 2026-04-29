"""
mean_reversion.py — Statistical arbitrage mean-reversion signal.

Implements the Engle-Granger two-step cointegration procedure with a
dynamic hedge ratio via Kalman filter and half-life estimation via OLS.

Output: z-score of the spread, hedge ratio, and half-life estimate.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
from filterpy.kalman import KalmanFilter
from statsmodels.regression.linear_model import OLS
from statsmodels.tools import add_constant
from statsmodels.tsa.stattools import adfuller

from research.kronos_py.signals.base_signal import Signal


class MeanReversionSignal(Signal):
    """Stat-arb mean reversion signal using cointegration.

    Procedure
    ---------
    1. **Engle-Granger two-step**:
       - OLS regression of asset Y on asset X → residuals.
       - ADF test on residuals for stationarity (p < ``adf_pvalue``).

    2. **Dynamic hedge ratio** via Kalman filter (``filterpy``):
       - State: hedge ratio β.
       - Observation: Y_t = β * X_t + ε_t.
       - Produces a time-varying hedge ratio.

    3. **Half-life estimation**:
       - OLS: Δspread ~ spread_{t-1}
       - half_life = -ln(2) / β_OLS

    Parameters
    ----------
    adf_pvalue : float
        Maximum ADF p-value to declare cointegration.  Default: 0.05.
    kalman_transition_cov : float
        Transition covariance for the Kalman filter.  Larger values
        allow the hedge ratio to adapt faster.  Default: 1e-4.
    kalman_observation_cov : float
        Observation noise covariance.  Default: 1.0.
    zscore_window : int
        Rolling window for z-score computation.  Default: 21.
    """

    def __init__(
        self,
        adf_pvalue: float = 0.05,
        kalman_transition_cov: float = 1e-4,
        kalman_observation_cov: float = 1.0,
        zscore_window: int = 21,
    ):
        self.adf_pvalue = adf_pvalue
        self.kalman_transition_cov = kalman_transition_cov
        self.kalman_observation_cov = kalman_observation_cov
        self.zscore_window = zscore_window

    def compute(self, ticks: pd.DataFrame, as_of_date: date) -> pd.Series:
        """Compute mean-reversion signal for a pair of instruments.

        Expects ``ticks`` to contain exactly 2 distinct ``instrument_id``
        values.  Uses daily close prices derived from ``last_price``.

        Args:
            ticks:       Tick DataFrame with instrument_id, last_price,
                         exchange_ts_ns columns.
            as_of_date:  Observation boundary.

        Returns:
            pd.Series with keys:
              - ``z_score``:     Current z-score of the spread.
              - ``hedge_ratio``: Current dynamic hedge ratio (Kalman).
              - ``half_life``:   Estimated mean-reversion half-life (days).
              - ``is_cointegrated``: bool, ADF test result.
              - ``adf_pvalue``:  Actual ADF p-value.
        """
        self.validate_no_lookahead(ticks, as_of_date)

        instruments = ticks["instrument_id"].unique()
        if len(instruments) != 2:
            raise ValueError(
                f"MeanReversionSignal requires exactly 2 instruments, "
                f"got {len(instruments)}."
            )

        # ── Daily close prices ────────────────────────────────────
        df = ticks.copy()
        df["date"] = pd.to_datetime(
            df["exchange_ts_ns"], unit="ns", utc=True
        ).dt.date

        daily = (
            df.sort_values("exchange_ts_ns")
            .groupby(["instrument_id", "date"])["last_price"]
            .last()
            .unstack(level="instrument_id")
        )
        daily = daily.dropna()

        if len(daily) < self.zscore_window + 5:
            return pd.Series(
                {
                    "z_score": np.nan,
                    "hedge_ratio": np.nan,
                    "half_life": np.nan,
                    "is_cointegrated": False,
                    "adf_pvalue": 1.0,
                },
                name="mean_reversion",
            )

        y_id, x_id = instruments[0], instruments[1]
        y = daily[y_id].values.astype(np.float64)
        x = daily[x_id].values.astype(np.float64)

        # ── Step 1: Engle-Granger OLS + ADF ───────────────────────
        x_const = add_constant(x)
        ols_result = OLS(y, x_const).fit()
        residuals = ols_result.resid
        adf_stat, adf_p, *_ = adfuller(residuals, maxlag=1)
        is_cointegrated = adf_p < self.adf_pvalue

        # ── Step 2: Kalman filter for dynamic hedge ratio ─────────
        hedge_ratios = self._kalman_hedge_ratio(y, x)
        current_hedge = hedge_ratios[-1]

        # ── Spread using dynamic hedge ratio ──────────────────────
        spread = y - hedge_ratios * x

        # ── Step 3: Half-life via OLS on spread ───────────────────
        half_life = self._estimate_half_life(spread)

        # ── Z-score of spread ─────────────────────────────────────
        spread_series = pd.Series(spread)
        rolling_mean = spread_series.rolling(self.zscore_window).mean()
        rolling_std = spread_series.rolling(self.zscore_window).std()
        z_series = (spread_series - rolling_mean) / rolling_std.replace(0, np.nan)
        current_z = z_series.iloc[-1]

        return pd.Series(
            {
                "z_score": current_z,
                "hedge_ratio": current_hedge,
                "half_life": half_life,
                "is_cointegrated": is_cointegrated,
                "adf_pvalue": adf_p,
            },
            name="mean_reversion",
        )

    def _kalman_hedge_ratio(self, y: np.ndarray, x: np.ndarray) -> np.ndarray:
        """Estimate time-varying hedge ratio via Kalman filter.

        State model:
            β_{t+1} = β_t + w_t,   w_t ~ N(0, Q)
        Observation model:
            y_t = β_t * x_t + v_t, v_t ~ N(0, R)

        Returns:
            np.ndarray of hedge ratios, one per observation.
        """
        n = len(y)
        kf = KalmanFilter(dim_x=1, dim_z=1)

        # Initial state: OLS hedge ratio.
        x_const = add_constant(x[:min(20, n)])
        init_ols = OLS(y[:min(20, n)], x_const).fit()
        kf.x = np.array([[init_ols.params[1]]])

        kf.F = np.array([[1.0]])  # State transition: random walk.
        kf.P = np.array([[1.0]])  # Initial covariance.
        kf.Q = np.array([[self.kalman_transition_cov]])
        kf.R = np.array([[self.kalman_observation_cov]])

        hedge_ratios = np.empty(n, dtype=np.float64)
        for i in range(n):
            kf.H = np.array([[x[i]]])
            kf.predict()
            kf.update(np.array([[y[i]]]))
            hedge_ratios[i] = kf.x[0, 0]

        return hedge_ratios

    @staticmethod
    def _estimate_half_life(spread: np.ndarray) -> float:
        """Estimate mean-reversion half-life from spread series.

        Fits OLS: Δspread_t = α + β * spread_{t-1} + ε_t
        Half-life = -ln(2) / β

        Returns:
            Half-life in trading days.  Returns NaN if β >= 0
            (no mean reversion).
        """
        spread_lag = spread[:-1]
        delta_spread = np.diff(spread)

        if len(spread_lag) < 3:
            return np.nan

        x = add_constant(spread_lag)
        result = OLS(delta_spread, x).fit()
        beta = result.params[1]

        if beta >= 0:
            return np.nan

        return -np.log(2) / beta
