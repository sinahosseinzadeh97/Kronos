"""
base_signal.py — Abstract base class for all Kronos research signals.

Enforces three invariants on every signal computation:
  1. No lookahead bias: all tick timestamps must precede as_of_date.
  2. Vectorized execution: subclass source must not contain iterrows(),
     itertuples(), or row-wise apply() calls.
  3. Explicit temporal boundary: as_of_date is always required.
"""

from __future__ import annotations

import inspect
import re
from abc import ABC, abstractmethod
from datetime import date, datetime, timezone

import pandas as pd


class LookaheadViolationError(Exception):
    """Raised when signal computation would use future data."""

    def __init__(self, n_violations: int, latest_ts_ns: int, boundary_ns: int):
        super().__init__(
            f"Lookahead violation: {n_violations} ticks have timestamps after "
            f"as_of_date boundary. Latest tick ts_ns={latest_ts_ns}, "
            f"boundary_ns={boundary_ns}."
        )
        self.n_violations = n_violations
        self.latest_ts_ns = latest_ts_ns
        self.boundary_ns = boundary_ns


class VectorizationError(Exception):
    """Raised when a signal subclass uses non-vectorized pandas iteration."""

    def __init__(self, class_name: str, pattern: str):
        super().__init__(
            f"KR001: {class_name} uses '{pattern}' — non-vectorized iteration "
            f"is prohibited in Kronos research signals. Use vectorized pandas "
            f"operations (groupby/transform, rolling, numpy) instead."
        )
        self.class_name = class_name
        self.pattern = pattern


# Patterns that indicate non-vectorized row iteration.
_BANNED_PATTERNS = [
    (r"\.iterrows\s*\(", "iterrows()"),
    (r"\.itertuples\s*\(", "itertuples()"),
    (r"\.apply\s*\([^)]*axis\s*=\s*1", "apply(axis=1)"),
]


class Signal(ABC):
    """Abstract base class for Kronos research signals.

    Every signal must implement ``compute()`` which receives a tick DataFrame
    and an ``as_of_date`` observation boundary.  The base class enforces:

    - **No lookahead**: ``validate_no_lookahead()`` checks that no tick
      timestamp exceeds the end-of-day nanosecond boundary of ``as_of_date``.
    - **Vectorized**: ``_check_vectorized()`` scans the subclass source for
      banned iteration patterns (iterrows, itertuples, apply with axis=1).

    Subclasses MUST call ``super().validate_no_lookahead(ticks, as_of_date)``
    at the top of their ``compute()`` implementation.
    """

    def __init_subclass__(cls, **kwargs):
        """Validate vectorization constraint on subclass definition."""
        super().__init_subclass__(**kwargs)
        # Skip the check for abstract classes (intermediate bases).
        if inspect.isabstract(cls):
            return
        cls._check_vectorized()

    @abstractmethod
    def compute(self, ticks: pd.DataFrame, as_of_date: date) -> pd.Series:
        """Compute the signal value from tick data.

        Args:
            ticks:       DataFrame with columns matching market_data.fbs
                         (must include ``exchange_ts_ns``).
            as_of_date:  Observation boundary — no data after this date
                         may influence the signal.

        Returns:
            pd.Series with signal values, indexed consistently with input.
        """
        ...

    def validate_no_lookahead(
        self, ticks: pd.DataFrame, as_of_date: date
    ) -> None:
        """Assert that no tick timestamp exceeds the as_of_date boundary.

        The boundary is the last nanosecond of ``as_of_date`` in UTC
        (23:59:59.999999999).

        Raises:
            LookaheadViolationError: If any tick has exchange_ts_ns > boundary.
            ValueError: If ``exchange_ts_ns`` column is missing.
        """
        if "exchange_ts_ns" not in ticks.columns:
            raise ValueError(
                "Tick DataFrame must contain 'exchange_ts_ns' column "
                "for lookahead validation."
            )

        if ticks.empty:
            return

        boundary_ns = _date_to_eod_ns(as_of_date)

        # Vectorized check — no iteration.
        violations = ticks["exchange_ts_ns"] > boundary_ns
        n_violations = violations.sum()

        if n_violations > 0:
            latest = int(ticks.loc[violations, "exchange_ts_ns"].max())
            raise LookaheadViolationError(n_violations, latest, boundary_ns)

    @classmethod
    def _check_vectorized(cls) -> None:
        """Scan the subclass source code for banned iteration patterns.

        Raises:
            VectorizationError: If iterrows(), itertuples(), or
                apply(axis=1) is detected in the source.
        """
        try:
            source = inspect.getsource(cls)
        except (OSError, TypeError):
            # Cannot inspect (e.g., built-in or dynamically generated).
            return

        for pattern, label in _BANNED_PATTERNS:
            if re.search(pattern, source):
                raise VectorizationError(cls.__name__, label)


def _date_to_eod_ns(d: date) -> int:
    """Convert a date to end-of-day nanoseconds since epoch (UTC).

    Returns the last nanosecond of the given date:
    ``date 00:00:00 UTC + 86400s - 1ns``.
    """
    dt = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    ns = int(dt.timestamp() * 1_000_000_000)
    return ns + 86_400_000_000_000 - 1
