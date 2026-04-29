"""
point_in_time.py — Bi-temporal point-in-time query engine.

Enforces bi-temporal semantics: always filters recorded_at <= as_of_date.
This prevents lookahead by ensuring only data that was actually recorded
before the observation point is returned.
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime

import psycopg2

from data.exceptions import AsOfDateViolationError

logger = logging.getLogger(__name__)


class PointInTimeQuery:
    """Bi-temporal query engine backed by TimescaleDB bi_temporal_records.

    Every query enforces recorded_at <= as_of_date to guarantee
    point-in-time correctness for backtesting and research.
    """

    def __init__(
        self,
        pg_dsn: str | None = None,
        pg_conn=None,
    ):
        self._pg_dsn = pg_dsn or (
            "postgresql://kronos:kronos@localhost:"
            + os.environ.get("KRONOS_PG_PORT", "5433")
            + "/kronos"
        )
        self._pg_conn = pg_conn

    def _ensure_conn(self):
        if self._pg_conn is None or self._pg_conn.closed:
            self._pg_conn = psycopg2.connect(self._pg_dsn)
        return self._pg_conn

    def close(self) -> None:
        if self._pg_conn and not self._pg_conn.closed:
            self._pg_conn.close()

    def get_as_of(
        self,
        entity_type: str,
        entity_id: str,
        as_of_date: date | datetime | None = None,
    ) -> dict | None:
        """Retrieve the most recent record for an entity as of a given date.

        Bi-temporal semantics:
          - Filters recorded_at <= as_of_date (system time)
          - Filters valid_from <= as_of_date AND (valid_to IS NULL OR valid_to > as_of_date)
          - Returns the record with the latest recorded_at (most recent knowledge)

        Args:
            entity_type: Type of entity (e.g., "price_adjustment").
            entity_id:   Entity identifier (e.g., instrument_id as string).
            as_of_date:  The observation point. REQUIRED.

        Returns:
            dict with payload and metadata, or None if no record found.

        Raises:
            AsOfDateViolationError: If as_of_date is None.
        """
        if as_of_date is None:
            raise AsOfDateViolationError()

        conn = self._ensure_conn()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT entity_type, entity_id, valid_from, valid_to,
                       recorded_at, payload
                FROM kronos.bi_temporal_records
                WHERE entity_type = %s
                  AND entity_id = %s
                  AND recorded_at <= %s
                  AND valid_from <= %s
                  AND (valid_to IS NULL OR valid_to > %s)
                ORDER BY recorded_at DESC
                LIMIT 1
                """,
                (entity_type, entity_id, as_of_date, as_of_date, as_of_date),
            )
            row = cur.fetchone()

        if row is None:
            return None

        return {
            "entity_type": row[0],
            "entity_id": row[1],
            "valid_from": row[2],
            "valid_to": row[3],
            "recorded_at": row[4],
            "payload": row[5],
        }

    def get_history(
        self,
        entity_type: str,
        entity_id: str,
        as_of_date: date | datetime | None = None,
    ) -> list[dict]:
        """Retrieve the full recorded history of an entity as known at as_of_date.

        Returns all records with recorded_at <= as_of_date, ordered by
        recorded_at descending (newest knowledge first).

        Raises:
            AsOfDateViolationError: If as_of_date is None.
        """
        if as_of_date is None:
            raise AsOfDateViolationError()

        conn = self._ensure_conn()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT entity_type, entity_id, valid_from, valid_to,
                       recorded_at, payload
                FROM kronos.bi_temporal_records
                WHERE entity_type = %s
                  AND entity_id = %s
                  AND recorded_at <= %s
                ORDER BY recorded_at DESC
                """,
                (entity_type, entity_id, as_of_date),
            )
            rows = cur.fetchall()

        return [
            {
                "entity_type": r[0],
                "entity_id": r[1],
                "valid_from": r[2],
                "valid_to": r[3],
                "recorded_at": r[4],
                "payload": r[5],
            }
            for r in rows
        ]
