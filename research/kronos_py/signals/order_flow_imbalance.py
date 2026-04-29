"""
order_flow_imbalance.py — Order Flow Imbalance (OFI) signal from L2 book data.

Formula:
    OFI = Δ(bid_size at best bid) - Δ(ask_size at best ask)

Normalized by total volume over trailing N ticks.

This signal requires real tick data with L2 book fields:
  bid_price, ask_price, bid_size, ask_size, last_size.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from research.kronos_py.signals.base_signal import Signal


class OrderFlowImbalanceSignal(Signal):
    """Order Flow Imbalance (OFI) from Level-2 book data.

    OFI captures the net change in resting liquidity at the top of book.
    A positive OFI indicates buying pressure (bid replenishment exceeds
    ask erosion); negative indicates selling pressure.

    Computation (fully vectorized)
    ------------------------------
    For each tick *t*:

    1. Determine if the best bid/ask prices changed from *t-1*.
    2. If best bid unchanged: ``Δbid = bid_size_t - bid_size_{t-1}``
       If best bid improved (went up): ``Δbid = +bid_size_t``
       If best bid deteriorated: ``Δbid = -bid_size_{t-1}``
    3. Mirror logic for ask side (reversed signs).
    4. ``OFI_t = Δbid - Δask``
    5. Normalize: ``OFI_normalized = OFI_cumsum / trailing_volume``

    Parameters
    ----------
    trailing_ticks : int
        Number of trailing ticks for volume normalization.  Default: 100.

    Notes
    -----
    No approximations.  Requires actual L2 tick data with
    bid_price, ask_price, bid_size, ask_size, last_size columns.
    """

    REQUIRED_COLUMNS = [
        "instrument_id",
        "exchange_ts_ns",
        "bid_price",
        "ask_price",
        "bid_size",
        "ask_size",
        "last_size",
    ]

    def __init__(self, trailing_ticks: int = 100):
        self.trailing_ticks = trailing_ticks

    def compute(self, ticks: pd.DataFrame, as_of_date: date) -> pd.Series:
        """Compute OFI signal from L2 tick data.

        Args:
            ticks:       DataFrame with L2 book columns.
            as_of_date:  Observation boundary.

        Returns:
            pd.Series of normalized OFI values, indexed like the input.

        Raises:
            ValueError: If required L2 columns are missing.
        """
        self.validate_no_lookahead(ticks, as_of_date)

        missing = set(self.REQUIRED_COLUMNS) - set(ticks.columns)
        if missing:
            raise ValueError(
                f"OrderFlowImbalanceSignal requires columns {missing}. "
                f"This signal needs real L2 tick data — no approximations."
            )

        if ticks.empty:
            return pd.Series(dtype=np.float64, name="ofi")

        # Sort by time within each instrument.
        df = ticks.sort_values(["instrument_id", "exchange_ts_ns"]).copy()

        # ── Per-instrument OFI computation (vectorized via groupby) ──
        result = df.groupby("instrument_id", group_keys=False).apply(
            self._compute_instrument_ofi
        )

        result.name = "ofi"
        return result

    def _compute_instrument_ofi(self, df: pd.DataFrame) -> pd.Series:
        """Compute OFI for a single instrument's tick stream.

        Uses vectorized shift/diff operations — no iteration.
        """
        bid_price = df["bid_price"].values.astype(np.float64)
        ask_price = df["ask_price"].values.astype(np.float64)
        bid_size = df["bid_size"].values.astype(np.float64)
        ask_size = df["ask_size"].values.astype(np.float64)
        last_size = df["last_size"].values.astype(np.float64)

        n = len(df)
        delta_bid = np.zeros(n, dtype=np.float64)
        delta_ask = np.zeros(n, dtype=np.float64)

        # Vectorized: compare current prices to previous prices.
        # bid_price[i] vs bid_price[i-1]
        bid_unchanged = np.zeros(n, dtype=bool)
        bid_improved = np.zeros(n, dtype=bool)
        bid_deteriorated = np.zeros(n, dtype=bool)

        bid_unchanged[1:] = bid_price[1:] == bid_price[:-1]
        bid_improved[1:] = bid_price[1:] > bid_price[:-1]
        bid_deteriorated[1:] = bid_price[1:] < bid_price[:-1]

        # Δbid logic:
        # Unchanged: bid_size_t - bid_size_{t-1}
        delta_bid[1:] = np.where(
            bid_unchanged[1:],
            bid_size[1:] - bid_size[:-1],
            np.where(
                bid_improved[1:],
                bid_size[1:],
                -bid_size[:-1],
            ),
        )

        # Ask side (mirrored):
        ask_unchanged = np.zeros(n, dtype=bool)
        ask_improved = np.zeros(n, dtype=bool)  # ask went down (better for buyer)
        ask_deteriorated = np.zeros(n, dtype=bool)

        ask_unchanged[1:] = ask_price[1:] == ask_price[:-1]
        ask_improved[1:] = ask_price[1:] < ask_price[:-1]
        ask_deteriorated[1:] = ask_price[1:] > ask_price[:-1]

        # Δask logic:
        delta_ask[1:] = np.where(
            ask_unchanged[1:],
            ask_size[1:] - ask_size[:-1],
            np.where(
                ask_improved[1:],
                ask_size[1:],
                -ask_size[:-1],
            ),
        )

        # OFI = Δbid - Δask
        ofi = delta_bid - delta_ask

        # Normalize by trailing volume.
        trailing_vol = pd.Series(last_size).rolling(
            window=self.trailing_ticks, min_periods=1
        ).sum().values

        # Avoid division by zero.
        trailing_vol = np.where(trailing_vol == 0, 1.0, trailing_vol)
        ofi_normalized = ofi / trailing_vol

        return pd.Series(ofi_normalized, index=df.index)
