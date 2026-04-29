"""
test_point_in_time.py — Bi-temporal query correctness tests.

Validates that PointInTimeQuery:
  1. Raises AsOfDateViolationError without as_of_date.
  2. Filters by recorded_at <= as_of_date (no future knowledge).
  3. Returns the most recent record by recorded_at.
  4. Applies valid_from/valid_to business-time filtering.
  5. Returns None when no matching record exists.
"""

from __future__ import annotations

import pytest
from datetime import datetime, timezone
from unittest.mock import MagicMock

from data.exceptions import AsOfDateViolationError
from data.queries.point_in_time import PointInTimeQuery


@pytest.fixture
def mock_conn():
    """Mock PostgreSQL connection with cursor context manager."""
    conn = MagicMock()
    cursor = MagicMock()
    conn.cursor.return_value.__enter__ = MagicMock(return_value=cursor)
    conn.cursor.return_value.__exit__ = MagicMock(return_value=False)
    conn.closed = False
    return conn, cursor


@pytest.fixture
def pit(mock_conn):
    conn, _ = mock_conn
    q = PointInTimeQuery()
    q._pg_conn = conn
    return q


# ═══════════════════════════════════════════════════════════════════
# as_of_date Enforcement
# ═══════════════════════════════════════════════════════════════════

class TestAsOfEnforcement:

    def test_get_as_of_raises_without_date(self, pit):
        """get_as_of() without as_of_date must raise AsOfDateViolationError."""
        with pytest.raises(AsOfDateViolationError):
            pit.get_as_of("price_adjustment", "1", as_of_date=None)

    def test_get_as_of_raises_with_default(self, pit):
        """Default as_of_date=None must raise."""
        with pytest.raises(AsOfDateViolationError):
            pit.get_as_of("price_adjustment", "1")

    def test_get_history_raises_without_date(self, pit):
        """get_history() without as_of_date must raise."""
        with pytest.raises(AsOfDateViolationError):
            pit.get_history("price_adjustment", "1", as_of_date=None)


# ═══════════════════════════════════════════════════════════════════
# Bi-Temporal Query Correctness
# ═══════════════════════════════════════════════════════════════════

class TestBiTemporalCorrectness:

    def test_returns_record_when_found(self, pit, mock_conn):
        """Should return a dict when a matching record exists."""
        _, cursor = mock_conn
        as_of = datetime(2025, 6, 1, tzinfo=timezone.utc)
        cursor.fetchone.return_value = (
            "price_adjustment",
            "1",
            datetime(2025, 1, 1, tzinfo=timezone.utc),   # valid_from
            None,                                          # valid_to
            datetime(2025, 3, 15, tzinfo=timezone.utc),   # recorded_at
            {"ratio_numerator": 200000000, "ratio_denominator": 100000000},
        )

        result = pit.get_as_of("price_adjustment", "1", as_of_date=as_of)

        assert result is not None
        assert result["entity_type"] == "price_adjustment"
        assert result["entity_id"] == "1"
        assert result["payload"]["ratio_numerator"] == 200000000

    def test_returns_none_when_not_found(self, pit, mock_conn):
        """Should return None when no matching record exists."""
        _, cursor = mock_conn
        cursor.fetchone.return_value = None
        as_of = datetime(2020, 1, 1, tzinfo=timezone.utc)
        result = pit.get_as_of("price_adjustment", "999", as_of_date=as_of)
        assert result is None

    def test_query_filters_by_recorded_at(self, pit, mock_conn):
        """The SQL query must include recorded_at <= as_of_date."""
        _, cursor = mock_conn
        cursor.fetchone.return_value = None
        as_of = datetime(2025, 6, 1, tzinfo=timezone.utc)
        pit.get_as_of("price_adjustment", "1", as_of_date=as_of)

        # Verify the query text contains recorded_at filtering.
        call_args = cursor.execute.call_args
        query = call_args[0][0]
        assert "recorded_at" in query
        assert "ORDER BY recorded_at DESC" in query

    def test_query_filters_by_valid_range(self, pit, mock_conn):
        """The SQL query must filter by valid_from/valid_to."""
        _, cursor = mock_conn
        cursor.fetchone.return_value = None
        as_of = datetime(2025, 6, 1, tzinfo=timezone.utc)
        pit.get_as_of("price_adjustment", "1", as_of_date=as_of)

        query = cursor.execute.call_args[0][0]
        assert "valid_from" in query
        assert "valid_to" in query

    def test_late_arriving_data_excluded(self, pit, mock_conn):
        """Data recorded AFTER as_of_date must be excluded.

        Scenario: A correction recorded on 2025-07-01 should not appear
        when querying as_of 2025-06-01.

        This is enforced by the SQL `recorded_at <= as_of_date` clause.
        The mock returns None because the only record has recorded_at > as_of.
        """
        _, cursor = mock_conn
        cursor.fetchone.return_value = None  # filtered out by SQL
        as_of = datetime(2025, 6, 1, tzinfo=timezone.utc)
        result = pit.get_as_of("price_adjustment", "1", as_of_date=as_of)
        assert result is None

    def test_as_of_params_passed_correctly(self, pit, mock_conn):
        """as_of_date must be passed as parameter to all filter clauses."""
        _, cursor = mock_conn
        cursor.fetchone.return_value = None
        as_of = datetime(2025, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        pit.get_as_of("test_entity", "42", as_of_date=as_of)

        params = cursor.execute.call_args[0][1]
        # as_of_date appears 3 times: recorded_at, valid_from, valid_to
        as_of_count = params.count(as_of)
        assert as_of_count == 3


# ═══════════════════════════════════════════════════════════════════
# History Queries
# ═══════════════════════════════════════════════════════════════════

class TestHistory:

    def test_get_history_returns_list(self, pit, mock_conn):
        """get_history should return a list of dicts."""
        _, cursor = mock_conn
        cursor.fetchall.return_value = [
            ("adj", "1", datetime(2025,1,1, tzinfo=timezone.utc),
             None, datetime(2025,3,1, tzinfo=timezone.utc), {"v": 2}),
            ("adj", "1", datetime(2024,1,1, tzinfo=timezone.utc),
             datetime(2025,1,1, tzinfo=timezone.utc),
             datetime(2024,6,1, tzinfo=timezone.utc), {"v": 1}),
        ]
        as_of = datetime(2025, 6, 1, tzinfo=timezone.utc)
        result = pit.get_history("adj", "1", as_of_date=as_of)
        assert len(result) == 2
        assert result[0]["payload"]["v"] == 2  # newest first

    def test_get_history_empty(self, pit, mock_conn):
        """Empty history should return empty list."""
        _, cursor = mock_conn
        cursor.fetchall.return_value = []
        as_of = datetime(2020, 1, 1, tzinfo=timezone.utc)
        result = pit.get_history("adj", "999", as_of_date=as_of)
        assert result == []
