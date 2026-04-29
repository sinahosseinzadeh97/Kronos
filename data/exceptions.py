"""
data/exceptions.py — Domain-specific exceptions for the Kronos data layer.

These exceptions enforce hard constraints:
  - No universe construction without an explicit as_of_date.
  - No tick loading where as_of_date < end_date (lookahead bias).
  - No bi-temporal queries without as_of_date.
"""


class KronosDataError(Exception):
    """Base exception for all Kronos data layer errors."""

    pass


class UniverseAsOfError(KronosDataError):
    """Raised when universe_builder is called without an explicit as_of_date.

    The universe_builder.build_universe() function is the ONLY permitted way
    to construct a backtest universe. It MUST receive an as_of_date to
    guarantee survivorship-bias-free universe construction.
    """

    def __init__(self, msg: str | None = None):
        super().__init__(
            msg
            or "as_of_date is required for universe construction. "
            "Direct table queries without temporal filtering are prohibited."
        )


class LookaheadBiasError(KronosDataError):
    """Raised when tick_loader detects a potential lookahead bias.

    This occurs when as_of_date < end_date, meaning the query would
    return data that was not yet available at the supposed observation
    point. This is a fatal error in backtesting — no silent truncation.
    """

    def __init__(self, as_of_date, end_date):
        super().__init__(
            f"Lookahead bias detected: as_of_date ({as_of_date}) < end_date ({end_date}). "
            f"Cannot load ticks that were not yet available at observation time."
        )
        self.as_of_date = as_of_date
        self.end_date = end_date


class AsOfDateViolationError(KronosDataError):
    """Raised when a bi-temporal query is attempted without as_of_date.

    Point-in-time queries MUST specify an as_of_date to enforce
    recorded_at filtering. Without it, the query would include
    data corrections that arrived after the observation point.
    """

    def __init__(self, msg: str | None = None):
        super().__init__(
            msg
            or "as_of_date is required for bi-temporal queries. "
            "Calling get_as_of() without as_of_date violates temporal correctness."
        )


class CorporateActionValidationError(KronosDataError):
    """Raised when a corporate action fails validation checks.

    Validations:
      - ratio_numerator and ratio_denominator must be positive.
      - effective_date must be a trading day.
      - instrument_id must exist in the instruments table.
    """

    def __init__(self, reason: str, action: dict | None = None):
        detail = f": {action}" if action else ""
        super().__init__(f"Corporate action validation failed — {reason}{detail}")
        self.reason = reason
        self.action = action


class SequenceGapError(KronosDataError):
    """Logged (not raised) when a sequence gap is detected in the tick stream.

    The tick ingestor does NOT stop on gaps — it logs the gap,
    inserts a sentinel row, and continues. This error class is
    used for structured gap logging.
    """

    def __init__(self, instrument_id: int, expected_seq: int, actual_seq: int):
        super().__init__(
            f"Sequence gap on instrument {instrument_id}: "
            f"expected {expected_seq}, got {actual_seq} "
            f"(gap of {actual_seq - expected_seq} messages)"
        )
        self.instrument_id = instrument_id
        self.expected_seq = expected_seq
        self.actual_seq = actual_seq
