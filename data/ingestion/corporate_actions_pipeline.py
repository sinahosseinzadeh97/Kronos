"""
corporate_actions_pipeline.py — Corporate actions ingestion and price adjustment.

Reads raw corporate action feed (CSV), validates, inserts into ClickHouse,
applies backward price adjustment, and versions the adjustment factor in TimescaleDB.

CSV columns: instrument_id,action_type,effective_date,ratio_numerator,ratio_denominator,cash_amount
All ratios/amounts are integers (× 10^8).
"""

from __future__ import annotations

import csv
import logging
import os
from datetime import date, datetime, timezone
from io import StringIO
from pathlib import Path

import psycopg2
import psycopg2.extras
from clickhouse_driver import Client as ClickHouseClient

from data.exceptions import CorporateActionValidationError

logger = logging.getLogger(__name__)

VALID_ACTION_TYPES = frozenset({"SPLIT", "DIVIDEND", "MERGER", "TICKER_CHANGE"})
TRADING_WEEKDAYS = frozenset(range(1, 6))  # Mon=1..Fri=5


class CorporateActionsPipeline:
    """Ingests, validates, and applies corporate actions."""

    def __init__(
        self,
        ch_client: ClickHouseClient | None = None,
        pg_dsn: str | None = None,
        ch_host: str = "localhost",
        ch_port: int = 9000,
        ch_database: str = "kronos",
        ch_user: str = "default",
        ch_password: str = "",
    ):
        self._ch = ch_client or ClickHouseClient(
            host=ch_host, port=ch_port, database=ch_database,
            user=ch_user, password=ch_password,
        )
        self._pg_dsn = pg_dsn or (
            "postgresql://kronos:kronos@localhost:"
            + os.environ.get("KRONOS_PG_PORT", "5433")
            + "/kronos"
        )
        self._pg_conn = None

    def _ensure_pg(self):
        if self._pg_conn is None or self._pg_conn.closed:
            self._pg_conn = psycopg2.connect(self._pg_dsn)
        return self._pg_conn

    def close(self) -> None:
        if self._pg_conn and not self._pg_conn.closed:
            self._pg_conn.close()
        if self._ch:
            self._ch.disconnect()

    # ── Validation ──────────────────────────────────────────────

    def _validate_action(self, action: dict) -> None:
        if action["action_type"] not in VALID_ACTION_TYPES:
            raise CorporateActionValidationError(
                f"Invalid action_type: {action['action_type']}", action)

        if action["ratio_numerator"] <= 0:
            raise CorporateActionValidationError(
                f"ratio_numerator must be positive, got {action['ratio_numerator']}", action)
        if action["ratio_denominator"] <= 0:
            raise CorporateActionValidationError(
                f"ratio_denominator must be positive, got {action['ratio_denominator']}", action)

        eff = action["effective_date"]
        if isinstance(eff, str):
            eff = date.fromisoformat(eff)
        if eff.isoweekday() not in TRADING_WEEKDAYS:
            raise CorporateActionValidationError(
                f"effective_date {eff} is not a trading day (weekend)", action)

        result = self._ch.execute(
            "SELECT count() FROM kronos.instruments WHERE instrument_id = %(iid)s",
            {"iid": action["instrument_id"]},
        )
        if result[0][0] == 0:
            raise CorporateActionValidationError(
                f"instrument_id {action['instrument_id']} not found", action)

    # ── Parsing ─────────────────────────────────────────────────

    def _parse_csv(self, csv_content: str) -> list[dict]:
        reader = csv.DictReader(StringIO(csv_content))
        actions = []
        for row in reader:
            actions.append({
                "instrument_id": int(row["instrument_id"]),
                "action_type": row["action_type"].strip().upper(),
                "effective_date": date.fromisoformat(row["effective_date"].strip()),
                "ratio_numerator": int(row["ratio_numerator"]),
                "ratio_denominator": int(row["ratio_denominator"]),
                "cash_amount": int(row["cash_amount"]),
            })
        return actions

    def _parse_csv_file(self, path: Path) -> list[dict]:
        return self._parse_csv(path.read_text(encoding="utf-8"))

    # ── ClickHouse insert ───────────────────────────────────────

    def _insert_action(self, action: dict) -> None:
        now = datetime.now(timezone.utc)
        self._ch.execute(
            """INSERT INTO kronos.corporate_actions (
                instrument_id, action_type, effective_date,
                ratio_numerator, ratio_denominator, cash_amount, recorded_at
            ) VALUES""",
            [(
                action["instrument_id"], action["action_type"],
                action["effective_date"], action["ratio_numerator"],
                action["ratio_denominator"], action["cash_amount"], now,
            )],
        )

    # ── Backward price adjustment ───────────────────────────────

    def _apply_price_adjustment(self, action: dict) -> int:
        if action["action_type"] not in ("SPLIT", "MERGER"):
            return 0

        iid = action["instrument_id"]
        eff = action["effective_date"]
        n, d = action["ratio_numerator"], action["ratio_denominator"]

        eff_dt = datetime(eff.year, eff.month, eff.day, tzinfo=timezone.utc)
        eff_ns = int(eff_dt.timestamp() * 1_000_000_000)

        # Integer arithmetic: preserves ×10^8 scaling. No floats.
        self._ch.execute(f"""
        ALTER TABLE kronos.ticks UPDATE
            bid_price  = bid_price  * {n} / {d},
            ask_price  = ask_price  * {n} / {d},
            bid_size   = bid_size   * {d} / {n},
            ask_size   = ask_size   * {d} / {n},
            last_price = last_price * {n} / {d},
            last_size  = last_size  * {d} / {n}
        WHERE instrument_id = {iid}
          AND exchange_ts_ns < {eff_ns}
          AND is_sentinel = 0
        """)
        logger.info("Applied %s %d/%d to instrument %d (before %s)",
                     action["action_type"], n, d, iid, eff)
        return 1

    # ── TimescaleDB versioning ──────────────────────────────────

    def _version_adjustment(self, action: dict) -> None:
        conn = self._ensure_pg()
        with conn.cursor() as cur:
            cur.execute(
                """INSERT INTO kronos.bi_temporal_records
                   (entity_type, entity_id, valid_from, valid_to, recorded_at, payload)
                   VALUES (%s, %s, %s, %s, NOW(), %s)""",
                (
                    "price_adjustment",
                    str(action["instrument_id"]),
                    action["effective_date"],
                    None,
                    psycopg2.extras.Json({
                        "action_type": action["action_type"],
                        "ratio_numerator": action["ratio_numerator"],
                        "ratio_denominator": action["ratio_denominator"],
                        "cash_amount": action["cash_amount"],
                    }),
                ),
            )
        conn.commit()

    # ── Public API ──────────────────────────────────────────────

    def process_csv(self, csv_content: str) -> dict:
        return self._process_actions(self._parse_csv(csv_content))

    def process_file(self, path: str | Path) -> dict:
        return self._process_actions(self._parse_csv_file(Path(path)))

    def _process_actions(self, actions: list[dict]) -> dict:
        summary = {"processed": 0, "adjusted": 0, "failed": 0, "errors": []}
        for action in actions:
            try:
                self._validate_action(action)
                self._insert_action(action)
                summary["adjusted"] += self._apply_price_adjustment(action)
                self._version_adjustment(action)
                summary["processed"] += 1
            except CorporateActionValidationError as e:
                logger.error("Validation failed: %s", e)
                summary["failed"] += 1
                summary["errors"].append(str(e))
            except Exception as e:
                logger.exception("Error processing action: %s", action)
                summary["failed"] += 1
                summary["errors"].append(str(e))
        return summary
