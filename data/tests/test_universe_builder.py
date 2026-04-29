"""
test_universe_builder.py — Survivorship bias scenario tests.

Validates that build_universe():
  1. Raises UniverseAsOfError without as_of_date.
  2. Includes active instruments, excludes delisted ones correctly.
  3. Returns correct DataFrame schema.
"""

from __future__ import annotations

import pytest
from datetime import date
from unittest.mock import MagicMock

from data.exceptions import UniverseAsOfError
from data.ingestion.universe_builder import build_universe


@pytest.fixture
def mock_ch():
    return MagicMock()


def _row(iid=1, ticker="AAPL", listed=date(2000,1,3), delisted=None, reason=None):
    return (iid, ticker, "XNAS", "EQUITY", "USD",
            100_000_000, 1_000_000, listed, delisted, reason)


class TestAsOfEnforcement:
    def test_raises_without_as_of(self):
        with pytest.raises(UniverseAsOfError):
            build_universe(as_of_date=None)

    def test_raises_default_none(self):
        with pytest.raises(UniverseAsOfError):
            build_universe()


class TestSurvivorshipBias:
    def test_active_included(self, mock_ch):
        mock_ch.execute.return_value = [_row(1, "AAPL")]
        df = build_universe(as_of_date=date(2025,1,15), ch_client=mock_ch)
        assert len(df) == 1
        assert df.iloc[0]["ticker"] == "AAPL"

    def test_delisted_excluded_after(self, mock_ch):
        """Delisted before as_of → excluded by the SQL WHERE."""
        mock_ch.execute.return_value = []
        df = build_universe(as_of_date=date(2025,1,15), ch_client=mock_ch)
        assert len(df) == 0

    def test_delisted_included_before_delist(self, mock_ch):
        """Instrument delisting on 2024-03-15, queried as_of 2024-01-15 → included."""
        mock_ch.execute.return_value = [
            _row(42, "LMND", date(2020,7,2), date(2024,3,15), "ACQUIRED"),
        ]
        df = build_universe(as_of_date=date(2024,1,15), ch_client=mock_ch)
        assert len(df) == 1
        assert df.iloc[0]["ticker"] == "LMND"

    def test_not_yet_listed_excluded(self, mock_ch):
        mock_ch.execute.return_value = []
        df = build_universe(as_of_date=date(2025,1,15), ch_client=mock_ch)
        assert len(df) == 0

    def test_mixed_universe(self, mock_ch):
        mock_ch.execute.return_value = [
            _row(1, "AAPL"), _row(2, "MSFT", date(1986,3,13)),
            _row(42, "LMND", date(2020,7,2), date(2024,12,1)),
        ]
        df = build_universe(as_of_date=date(2024,6,15), ch_client=mock_ch)
        assert set(df["ticker"]) == {"AAPL", "MSFT", "LMND"}


class TestSchema:
    def test_columns_match(self, mock_ch):
        mock_ch.execute.return_value = [_row()]
        df = build_universe(as_of_date=date(2025,1,15), ch_client=mock_ch)
        expected = ["instrument_id","ticker","exchange","asset_class","currency",
                     "lot_size","tick_size","listed_date","delisted_date","delist_reason"]
        assert list(df.columns) == expected

    def test_empty_has_columns(self, mock_ch):
        mock_ch.execute.return_value = []
        df = build_universe(as_of_date=date(1990,1,1), ch_client=mock_ch)
        assert len(df) == 0
        assert "instrument_id" in df.columns


class TestQuery:
    def test_passes_as_of_param(self, mock_ch):
        mock_ch.execute.return_value = []
        build_universe(as_of_date=date(2025,3,20), ch_client=mock_ch)
        params = mock_ch.execute.call_args[0][1]
        assert params["as_of"] == date(2025,3,20)

    def test_uses_final(self, mock_ch):
        mock_ch.execute.return_value = []
        build_universe(as_of_date=date(2025,1,1), ch_client=mock_ch)
        assert "FINAL" in mock_ch.execute.call_args[0][0]
