"""
test_tick_loader.py — Lookahead detection tests.

Validates that tick_loader.load_ticks():
  1. Raises LookaheadBiasError when as_of_date < end_date.
  2. Accepts valid parameters (as_of_date >= end_date).
  3. Excludes sentinel rows from results.
  4. Returns DataFrame with correct columns matching market_data.fbs.
"""

from __future__ import annotations

import pytest
from datetime import date
from unittest.mock import MagicMock

from data.exceptions import LookaheadBiasError
from data.queries.tick_loader import load_ticks, TICK_COLUMNS


@pytest.fixture
def mock_ch():
    return MagicMock()


# ═══════════════════════════════════════════════════════════════════
# Lookahead Bias Detection
# ═══════════════════════════════════════════════════════════════════

class TestLookaheadDetection:

    def test_raises_when_as_of_before_end(self):
        """as_of_date < end_date must raise LookaheadBiasError."""
        with pytest.raises(LookaheadBiasError) as exc_info:
            load_ticks(
                instrument_ids=[1],
                start_date=date(2025, 1, 1),
                end_date=date(2025, 6, 30),
                as_of_date=date(2025, 6, 15),  # before end_date
            )
        assert exc_info.value.as_of_date == date(2025, 6, 15)
        assert exc_info.value.end_date == date(2025, 6, 30)

    def test_raises_one_day_before(self):
        """Even one day of lookahead must be caught."""
        with pytest.raises(LookaheadBiasError):
            load_ticks(
                instrument_ids=[1],
                start_date=date(2025, 1, 1),
                end_date=date(2025, 3, 2),
                as_of_date=date(2025, 3, 1),
            )

    def test_accepts_as_of_equal_end(self, mock_ch):
        """as_of_date == end_date is valid (no lookahead)."""
        mock_ch.execute.return_value = []
        df = load_ticks(
            instrument_ids=[1],
            start_date=date(2025, 1, 1),
            end_date=date(2025, 3, 31),
            as_of_date=date(2025, 3, 31),
            ch_client=mock_ch,
        )
        assert len(df) == 0

    def test_accepts_as_of_after_end(self, mock_ch):
        """as_of_date > end_date is valid."""
        mock_ch.execute.return_value = []
        df = load_ticks(
            instrument_ids=[1],
            start_date=date(2025, 1, 1),
            end_date=date(2025, 3, 31),
            as_of_date=date(2025, 12, 31),
            ch_client=mock_ch,
        )
        assert len(df) == 0

    def test_error_message_contains_dates(self):
        """Error message must include both dates for debugging."""
        with pytest.raises(LookaheadBiasError, match="2025-06-15"):
            load_ticks(
                instrument_ids=[1],
                start_date=date(2025, 1, 1),
                end_date=date(2025, 6, 30),
                as_of_date=date(2025, 6, 15),
            )


# ═══════════════════════════════════════════════════════════════════
# DataFrame Output
# ═══════════════════════════════════════════════════════════════════

class TestDataFrameOutput:

    def test_columns_match_market_data_fbs(self, mock_ch):
        """Output columns must match market_data.fbs Tick fields."""
        mock_ch.execute.return_value = [
            (1, 1700000000000000000, 1700000000000100000,
             15000000000, 15010000000, 100000000, 200000000,
             15005000000, 50000000, 42),
        ]
        df = load_ticks(
            instrument_ids=[1],
            start_date=date(2023, 11, 14),
            end_date=date(2023, 11, 14),
            as_of_date=date(2023, 11, 14),
            ch_client=mock_ch,
        )
        assert list(df.columns) == TICK_COLUMNS
        assert len(df) == 1

    def test_empty_result_has_correct_columns(self, mock_ch):
        """Empty result must still have correct column names."""
        mock_ch.execute.return_value = []
        df = load_ticks(
            instrument_ids=[1, 2, 3],
            start_date=date(2025, 1, 1),
            end_date=date(2025, 1, 31),
            as_of_date=date(2025, 1, 31),
            ch_client=mock_ch,
        )
        assert list(df.columns) == TICK_COLUMNS
        assert len(df) == 0

    def test_multiple_instruments(self, mock_ch):
        """Should handle multiple instrument IDs."""
        mock_ch.execute.return_value = [
            (1, 1700000000000000000, 1700000000000100000,
             15000000000, 15010000000, 100000000, 200000000,
             15005000000, 50000000, 1),
            (2, 1700000000000000000, 1700000000000100000,
             25000000000, 25010000000, 300000000, 400000000,
             25005000000, 60000000, 1),
        ]
        df = load_ticks(
            instrument_ids=[1, 2],
            start_date=date(2023, 11, 14),
            end_date=date(2023, 11, 14),
            as_of_date=date(2023, 11, 14),
            ch_client=mock_ch,
        )
        assert len(df) == 2
        assert set(df["instrument_id"]) == {1, 2}


# ═══════════════════════════════════════════════════════════════════
# Query Verification
# ═══════════════════════════════════════════════════════════════════

class TestQueryConstruction:

    def test_excludes_sentinels(self, mock_ch):
        """Query must filter is_sentinel = 0."""
        mock_ch.execute.return_value = []
        load_ticks(
            instrument_ids=[1],
            start_date=date(2025, 1, 1),
            end_date=date(2025, 1, 31),
            as_of_date=date(2025, 1, 31),
            ch_client=mock_ch,
        )
        query = mock_ch.execute.call_args[0][0]
        assert "is_sentinel = 0" in query

    def test_passes_instrument_ids(self, mock_ch):
        """instrument_ids must be passed as query parameter."""
        mock_ch.execute.return_value = []
        load_ticks(
            instrument_ids=[1, 2, 3],
            start_date=date(2025, 1, 1),
            end_date=date(2025, 1, 31),
            as_of_date=date(2025, 1, 31),
            ch_client=mock_ch,
        )
        params = mock_ch.execute.call_args[1] or mock_ch.execute.call_args[0][1]
        assert params["iids"] == [1, 2, 3]

    def test_orders_by_instrument_and_time(self, mock_ch):
        """Results must be ordered by instrument_id, exchange_ts_ns."""
        mock_ch.execute.return_value = []
        load_ticks(
            instrument_ids=[1],
            start_date=date(2025, 1, 1),
            end_date=date(2025, 1, 31),
            as_of_date=date(2025, 1, 31),
            ch_client=mock_ch,
        )
        query = mock_ch.execute.call_args[0][0]
        assert "ORDER BY instrument_id, exchange_ts_ns" in query
