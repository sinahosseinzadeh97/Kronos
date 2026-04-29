"""
test_corporate_actions.py — Split adjustment correctness tests.

Validates that the CorporateActionsPipeline correctly:
  1. Validates action records (positive ratios, trading day, instrument exists).
  2. Applies backward price adjustment with integer arithmetic.
  3. Adjusts prices by ratio_numerator/ratio_denominator (no floats).
  4. Adjusts sizes inversely (denominator/numerator).
  5. Rejects invalid actions with CorporateActionValidationError.
"""

from __future__ import annotations

import pytest
from datetime import date
from unittest.mock import MagicMock, patch, call

from data.exceptions import CorporateActionValidationError
from data.ingestion.corporate_actions_pipeline import (
    CorporateActionsPipeline,
    VALID_ACTION_TYPES,
)


# ═══════════════════════════════════════════════════════════════════
# Fixtures
# ═══════════════════════════════════════════════════════════════════

@pytest.fixture
def mock_ch_client():
    """Mock ClickHouse client."""
    return MagicMock()


@pytest.fixture
def mock_pg_conn():
    """Mock PostgreSQL connection with cursor context manager."""
    conn = MagicMock()
    cursor = MagicMock()
    conn.cursor.return_value.__enter__ = MagicMock(return_value=cursor)
    conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    conn.closed = False
    return conn


@pytest.fixture
def pipeline(mock_ch_client, mock_pg_conn):
    """Pipeline with mocked database connections."""
    p = CorporateActionsPipeline(ch_client=mock_ch_client)
    p._pg_conn = mock_pg_conn
    return p


def _valid_split_action(
    instrument_id: int = 1,
    effective_date: date | None = None,
    ratio_n: int = 200_000_000,  # 2 × 10^8
    ratio_d: int = 100_000_000,  # 1 × 10^8
) -> dict:
    """Create a valid 2:1 split action for testing."""
    return {
        "instrument_id": instrument_id,
        "action_type": "SPLIT",
        "effective_date": effective_date or date(2025, 6, 2),  # Monday
        "ratio_numerator": ratio_n,
        "ratio_denominator": ratio_d,
        "cash_amount": 0,
    }


# ═══════════════════════════════════════════════════════════════════
# Validation Tests
# ═══════════════════════════════════════════════════════════════════

class TestValidation:
    """Tests for corporate action validation logic."""

    def test_valid_split_passes(self, pipeline, mock_ch_client):
        """A well-formed split action should pass validation."""
        # Instrument exists in ClickHouse.
        mock_ch_client.execute.return_value = [[1]]
        action = _valid_split_action()
        # Should not raise.
        pipeline._validate_action(action)

    def test_invalid_action_type_rejected(self, pipeline, mock_ch_client):
        """Unknown action_type must raise CorporateActionValidationError."""
        action = _valid_split_action()
        action["action_type"] = "BUYBACK"
        with pytest.raises(CorporateActionValidationError, match="Invalid action_type"):
            pipeline._validate_action(action)

    def test_zero_ratio_numerator_rejected(self, pipeline, mock_ch_client):
        """ratio_numerator <= 0 must raise."""
        mock_ch_client.execute.return_value = [[1]]
        action = _valid_split_action(ratio_n=0)
        with pytest.raises(CorporateActionValidationError, match="ratio_numerator"):
            pipeline._validate_action(action)

    def test_negative_ratio_denominator_rejected(self, pipeline, mock_ch_client):
        """ratio_denominator <= 0 must raise."""
        mock_ch_client.execute.return_value = [[1]]
        action = _valid_split_action(ratio_d=-100)
        with pytest.raises(CorporateActionValidationError, match="ratio_denominator"):
            pipeline._validate_action(action)

    def test_weekend_effective_date_rejected(self, pipeline, mock_ch_client):
        """effective_date on a weekend must raise."""
        mock_ch_client.execute.return_value = [[1]]
        # 2025-06-01 is a Sunday.
        action = _valid_split_action(effective_date=date(2025, 6, 1))
        with pytest.raises(CorporateActionValidationError, match="not a trading day"):
            pipeline._validate_action(action)

    def test_missing_instrument_rejected(self, pipeline, mock_ch_client):
        """instrument_id not in instruments table must raise."""
        mock_ch_client.execute.return_value = [[0]]
        action = _valid_split_action(instrument_id=99999)
        with pytest.raises(CorporateActionValidationError, match="not found"):
            pipeline._validate_action(action)

    def test_all_valid_action_types_accepted(self):
        """Ensure all valid action types are recognized."""
        assert VALID_ACTION_TYPES == {"SPLIT", "DIVIDEND", "MERGER", "TICKER_CHANGE"}


# ═══════════════════════════════════════════════════════════════════
# Price Adjustment Tests
# ═══════════════════════════════════════════════════════════════════

class TestPriceAdjustment:
    """Tests for backward price adjustment correctness."""

    def test_split_2_for_1_adjusts_prices(self, pipeline, mock_ch_client):
        """A 2:1 split should halve historical prices (multiply by 1/2)
        and double historical sizes (multiply by 2/1).

        In ×10^8 integer representation:
          ratio_numerator = 200_000_000 (i.e., 2.0)
          ratio_denominator = 100_000_000 (i.e., 1.0)

        The ALTER UPDATE query should use:
          price = price * 200_000_000 / 100_000_000
          size  = size  * 100_000_000 / 200_000_000
        """
        action = _valid_split_action()
        result = pipeline._apply_price_adjustment(action)

        assert result == 1  # adjustment was applied
        # Verify ALTER TABLE was called.
        alter_call = mock_ch_client.execute.call_args_list[-1]
        query = alter_call[0][0]
        assert "ALTER TABLE kronos.ticks" in query
        assert "bid_price" in query
        assert "200000000" in query
        assert "100000000" in query
        assert "is_sentinel = 0" in query

    def test_dividend_skips_adjustment(self, pipeline, mock_ch_client):
        """DIVIDEND actions should not trigger price adjustment."""
        action = _valid_split_action()
        action["action_type"] = "DIVIDEND"
        result = pipeline._apply_price_adjustment(action)
        assert result == 0

    def test_ticker_change_skips_adjustment(self, pipeline, mock_ch_client):
        """TICKER_CHANGE actions should not trigger price adjustment."""
        action = _valid_split_action()
        action["action_type"] = "TICKER_CHANGE"
        result = pipeline._apply_price_adjustment(action)
        assert result == 0

    def test_merger_applies_adjustment(self, pipeline, mock_ch_client):
        """MERGER actions should trigger price adjustment."""
        action = _valid_split_action()
        action["action_type"] = "MERGER"
        result = pipeline._apply_price_adjustment(action)
        assert result == 1

    def test_integer_arithmetic_no_floats(self, pipeline, mock_ch_client):
        """The ALTER UPDATE query must use integer multiplication/division,
        not floating-point. Verify no CAST to Float appears."""
        action = _valid_split_action(
            ratio_n=300_000_000,  # 3:1 split
            ratio_d=100_000_000,
        )
        pipeline._apply_price_adjustment(action)
        query = mock_ch_client.execute.call_args_list[-1][0][0]
        assert "Float" not in query
        assert "toFloat" not in query
        assert "CAST" not in query


# ═══════════════════════════════════════════════════════════════════
# CSV Parsing Tests
# ═══════════════════════════════════════════════════════════════════

class TestCSVParsing:
    """Tests for CSV parsing logic."""

    def test_parse_valid_csv(self, pipeline):
        """Valid CSV should parse into action dicts."""
        csv = (
            "instrument_id,action_type,effective_date,"
            "ratio_numerator,ratio_denominator,cash_amount\n"
            "1,SPLIT,2025-06-02,200000000,100000000,0\n"
        )
        actions = pipeline._parse_csv(csv)
        assert len(actions) == 1
        assert actions[0]["instrument_id"] == 1
        assert actions[0]["action_type"] == "SPLIT"
        assert actions[0]["effective_date"] == date(2025, 6, 2)
        assert actions[0]["ratio_numerator"] == 200_000_000
        assert actions[0]["ratio_denominator"] == 100_000_000
        assert actions[0]["cash_amount"] == 0

    def test_parse_multiple_rows(self, pipeline):
        """CSV with multiple rows should produce multiple actions."""
        csv = (
            "instrument_id,action_type,effective_date,"
            "ratio_numerator,ratio_denominator,cash_amount\n"
            "1,SPLIT,2025-06-02,200000000,100000000,0\n"
            "2,DIVIDEND,2025-06-03,0,100000000,50000000\n"
        )
        actions = pipeline._parse_csv(csv)
        assert len(actions) == 2
        assert actions[1]["action_type"] == "DIVIDEND"


# ═══════════════════════════════════════════════════════════════════
# End-to-End Pipeline Tests
# ═══════════════════════════════════════════════════════════════════

class TestEndToEnd:
    """Tests for the full process_csv pipeline."""

    def test_valid_action_processed_successfully(self, pipeline, mock_ch_client):
        """A valid action should be validated, inserted, adjusted, and versioned."""
        # Instrument exists.
        mock_ch_client.execute.return_value = [[1]]

        csv = (
            "instrument_id,action_type,effective_date,"
            "ratio_numerator,ratio_denominator,cash_amount\n"
            "1,SPLIT,2025-06-02,200000000,100000000,0\n"
        )
        result = pipeline.process_csv(csv)
        assert result["processed"] == 1
        assert result["failed"] == 0
        assert result["adjusted"] == 1

    def test_invalid_action_counted_as_failed(self, pipeline, mock_ch_client):
        """An invalid action should increment the failed counter."""
        csv = (
            "instrument_id,action_type,effective_date,"
            "ratio_numerator,ratio_denominator,cash_amount\n"
            "1,BUYBACK,2025-06-02,200000000,100000000,0\n"
        )
        result = pipeline.process_csv(csv)
        assert result["processed"] == 0
        assert result["failed"] == 1
        assert len(result["errors"]) == 1
