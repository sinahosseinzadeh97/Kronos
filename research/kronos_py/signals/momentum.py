"""
momentum.py — Cross-sectional momentum signal.

Computes risk-adjusted log-return momentum across configurable lookback
periods.  Returns are log returns (handles compounding correctly) and
risk-adjusted by dividing by realized volatility.

Output: composite z-score across lookback periods, cross-sectionally ranked.
"""

from __future__ import annotations

from datetime import date
from typing import Sequence

import numpy as np
import pandas as pd

from research.kronos_py.signals.base_signal import Signal


class MomentumSignal(Signal):
    """Cross-sectional momentum factor.

    For each lookback period *k*, computes:

        raw_mom_k = ln(price_t / price_{t-k})
        vol_k     = std(daily_log_returns, window=21)
        adj_mom_k = raw_mom_k / vol_k

    The final signal is the equal-weighted average of ``adj_mom_k`` across
    all lookback periods, then cross-sectionally z-scored.

    Parameters
    ----------
    lookback_periods : sequence of int
        Number of trading days for each momentum lookback.
        Default: ``[5, 21, 63]``.
    vol_window : int
        Rolling window for realized volatility estimation.
        Default: ``21`` (one trading month).
    """

    def __init__(
        self,
        lookback_periods: Sequence[int] = (5, 21, 63),
        vol_window: int = 21,
    ):
        self.lookback_periods = list(lookback_periods)
        self.vol_window = vol_window

    def compute(self, ticks: pd.DataFrame, as_of_date: date) -> pd.Series:
        """Compute cross-sectional momentum from daily close prices.

        Expects ``ticks`` to contain at minimum:
          - ``instrument_id``: int, instrument identifier
          - ``last_price``:    int64, last trade price (price × 10^8)
          - ``exchange_ts_ns``: int64, timestamp in nanoseconds

        The function:
          1. Resamples to daily close prices per instrument.
          2. Computes log returns.
          3. For each lookback, computes risk-adjusted momentum.
          4. Averages across lookbacks and z-scores cross-sectionally.

        Args:
            ticks:       Tick DataFrame.
            as_of_date:  Observation boundary.

        Returns:
            pd.Series indexed by instrument_id with the composite
            momentum z-score.  Higher = stronger momentum.
        """
        # ── Enforce no lookahead ──────────────────────────────────
        self.validate_no_lookahead(ticks, as_of_date)

        if ticks.empty:
            return pd.Series(dtype=np.float64, name="momentum")

        # ── Resample to daily closes ──────────────────────────────
        df = ticks.copy()
        df["date"] = pd.to_datetime(df["exchange_ts_ns"], unit="ns", utc=True).dt.date

        # Use last tick of each day as the daily close.
        daily = (
            df.sort_values("exchange_ts_ns")
            .groupby(["instrument_id", "date"])["last_price"]
            .last()
            .unstack(level="instrument_id")
        )

        if daily.empty or len(daily) < max(self.lookback_periods) + 1:
            return pd.Series(
                np.nan,
                index=daily.columns if not daily.empty else [],
                dtype=np.float64,
                name="momentum",
            )

        # ── Log returns (vectorized) ─────────────────────────────
        # Prices are int64; convert to float for log calculation.
        prices = daily.astype(np.float64)
        log_returns = np.log(prices / prices.shift(1))

        # ── Realized volatility ──────────────────────────────────
        realized_vol = log_returns.rolling(window=self.vol_window).std()

        # ── Risk-adjusted momentum per lookback ──────────────────
        adj_momentums = []
        for k in self.lookback_periods:
            raw_mom = np.log(prices / prices.shift(k))
            # Use vol at the current point (last row) for risk adjustment.
            adj_mom = raw_mom / realized_vol.replace(0, np.nan)
            adj_momentums.append(adj_mom)

        # ── Composite: average across lookbacks ──────────────────
        composite = pd.concat(adj_momentums).groupby(level=0).mean()

        # Take the last available observation (as of as_of_date).
        last_row = composite.iloc[-1]

        # ── Cross-sectional z-score ──────────────────────────────
        mean = last_row.mean()
        std = last_row.std()
        if std == 0 or np.isnan(std):
            z_scores = last_row * 0.0
        else:
            z_scores = (last_row - mean) / std

        z_scores.name = "momentum"
        return z_scores
