"""
triple_barrier.py — Triple barrier labeling for financial ML.

Assigns labels to return observations based on which barrier is hit first:
  +1  (take profit):  cumulative return hits +take_profit_bps
  -1  (stop loss):    cumulative return hits -stop_loss_bps
   0  (time expiry):  neither barrier hit within holding_period bars

Reference: Marcos López de Prado, "Advances in Financial Machine Learning"
           (Chapter 3: Meta-Labeling).
"""

from __future__ import annotations

import numpy as np
import pandas as pd


class TripleBarrierLabeler:
    """Triple barrier labeling for supervised ML in finance.

    Given a time series of returns, each observation is labeled based on
    which of three barriers is hit first by the cumulative forward return:

    Mathematical Definition
    -----------------------
    For observation at time *t*, compute the forward cumulative return
    path: ``cum_ret[t+1], cum_ret[t+2], ..., cum_ret[t+H]`` where
    ``H = holding_period``.

    - **Label = +1 (take profit):** The first time ``cum_ret[t+k]`` ≥
      ``take_profit_bps / 10000`` for some ``k ∈ [1, H]``, AND this
      occurs before the stop loss is hit.

    - **Label = -1 (stop loss):** The first time ``cum_ret[t+k]`` ≤
      ``-stop_loss_bps / 10000`` for some ``k ∈ [1, H]``, AND this
      occurs before the take profit is hit.

    - **Label = 0 (time expiry):** Neither barrier is hit within the
      holding period. The cumulative return stays within the band
      ``(-stop_loss_bps/10000, +take_profit_bps/10000)`` for all
      ``k ∈ [1, H]``.

    Parameters
    ----------
    take_profit_bps : float
        Upper barrier in basis points.  E.g. 50 = 0.50%.
    stop_loss_bps : float
        Lower barrier in basis points (positive number).  E.g. 30 = 0.30%.
    holding_period : int
        Maximum number of bars to hold before forced exit (time barrier).
    """

    def __init__(
        self,
        take_profit_bps: float = 50.0,
        stop_loss_bps: float = 50.0,
        holding_period: int = 21,
    ):
        if take_profit_bps <= 0:
            raise ValueError(
                f"take_profit_bps must be > 0, got {take_profit_bps}."
            )
        if stop_loss_bps <= 0:
            raise ValueError(
                f"stop_loss_bps must be > 0, got {stop_loss_bps}."
            )
        if holding_period < 1:
            raise ValueError(
                f"holding_period must be >= 1, got {holding_period}."
            )

        self.take_profit_bps = take_profit_bps
        self.stop_loss_bps = stop_loss_bps
        self.holding_period = holding_period

    def label(self, returns: pd.Series) -> pd.Series:
        """Apply triple barrier labeling to a return series.

        Args:
            returns: pd.Series of period returns (e.g., daily log returns).
                     Index is preserved in the output.

        Returns:
            pd.Series with values in {-1, 0, 1}, same index as input.
            Trailing observations where the holding period extends beyond
            the series are labeled NaN.
        """
        if returns.empty:
            return pd.Series(dtype=np.float64, name="label")

        ret_values = returns.values.astype(np.float64)
        n = len(ret_values)
        labels = np.full(n, np.nan, dtype=np.float64)

        tp_threshold = self.take_profit_bps / 10_000.0
        sl_threshold = self.stop_loss_bps / 10_000.0
        h = self.holding_period

        # Vectorized forward cumulative returns via a rolling approach.
        # For each starting index, we build the cumulative sum path.
        for i in range(n):
            end = min(i + h + 1, n)
            if i + 1 >= n:
                # No forward path available.
                labels[i] = np.nan
                continue

            # Forward cumulative return from position i.
            forward_rets = ret_values[i + 1 : end]
            cum_rets = np.cumsum(forward_rets)

            # Find first time each barrier is breached.
            tp_hits = np.where(cum_rets >= tp_threshold)[0]
            sl_hits = np.where(cum_rets <= -sl_threshold)[0]

            tp_first = tp_hits[0] if len(tp_hits) > 0 else h + 1
            sl_first = sl_hits[0] if len(sl_hits) > 0 else h + 1

            if tp_first <= sl_first and tp_first < h:
                labels[i] = 1.0
            elif sl_first < tp_first and sl_first < h:
                labels[i] = -1.0
            elif len(forward_rets) >= h:
                labels[i] = 0.0
            else:
                # Insufficient data for full holding period.
                labels[i] = np.nan

        result = pd.Series(labels, index=returns.index, name="label")
        return result

    def __repr__(self) -> str:
        return (
            f"TripleBarrierLabeler("
            f"take_profit_bps={self.take_profit_bps}, "
            f"stop_loss_bps={self.stop_loss_bps}, "
            f"holding_period={self.holding_period})"
        )
