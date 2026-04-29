"""
tick_loader.py — Tick data loader for backtesting.

Loads tick data from ClickHouse with strict lookahead prevention.
Returns a pandas DataFrame with columns matching schemas/market_data.fbs.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone

import pandas as pd
from clickhouse_driver import Client as ClickHouseClient

from data.exceptions import LookaheadBiasError

logger = logging.getLogger(__name__)

# Column names matching market_data.fbs Tick fields.
TICK_COLUMNS = [
    "instrument_id",
    "exchange_ts_ns",      # timestamp_ns in FlatBuffer
    "receive_ns",
    "bid_price",
    "ask_price",
    "bid_size",
    "ask_size",
    "last_price",
    "last_size",
    "sequence_num",
]


def load_ticks(
    instrument_ids: list[int],
    start_date: date,
    end_date: date,
    as_of_date: date,
    ch_client: ClickHouseClient | None = None,
    ch_host: str = "localhost",
    ch_port: int = 9000,
    ch_database: str = "kronos",
    ch_user: str = "default",
    ch_password: str = "",
) -> pd.DataFrame:
    """Load tick data for backtesting with strict lookahead prevention.

    Args:
        instrument_ids: List of instrument IDs to load.
        start_date:     Start of the date range (inclusive).
        end_date:       End of the date range (inclusive).
        as_of_date:     Observation point — must be >= end_date.
        ch_client:      Optional pre-existing ClickHouse client.

    Returns:
        pd.DataFrame with columns matching market_data.fbs field names.
        Excludes sentinel rows (is_sentinel = 0).

    Raises:
        LookaheadBiasError: If as_of_date < end_date.
    """
    # ── Lookahead guard ─────────────────────────────────────────
    if as_of_date < end_date:
        raise LookaheadBiasError(as_of_date, end_date)

    client = ch_client or ClickHouseClient(
        host=ch_host, port=ch_port, database=ch_database,
        user=ch_user, password=ch_password,
    )

    # Convert dates to nanosecond boundaries (UTC).
    start_ns = _date_to_ns(start_date)
    end_ns = _date_to_ns(end_date, end_of_day=True)

    query = """
    SELECT
        instrument_id,
        exchange_ts_ns,
        receive_ns,
        bid_price,
        ask_price,
        bid_size,
        ask_size,
        last_price,
        last_size,
        sequence_num
    FROM kronos.ticks
    WHERE instrument_id IN %(iids)s
      AND exchange_ts_ns >= %(start_ns)s
      AND exchange_ts_ns <= %(end_ns)s
      AND is_sentinel = 0
    ORDER BY instrument_id, exchange_ts_ns
    """

    rows = client.execute(
        query,
        {
            "iids": instrument_ids,
            "start_ns": start_ns,
            "end_ns": end_ns,
        },
    )

    df = pd.DataFrame(rows, columns=TICK_COLUMNS)

    logger.info(
        "Loaded %d ticks for %d instruments [%s, %s] as_of=%s",
        len(df), len(instrument_ids), start_date, end_date, as_of_date,
    )

    return df


def _date_to_ns(d: date, end_of_day: bool = False) -> int:
    """Convert a date to nanoseconds since epoch (UTC).

    If end_of_day is True, returns the last nanosecond of the day
    (23:59:59.999999999).
    """
    dt = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    ns = int(dt.timestamp() * 1_000_000_000)
    if end_of_day:
        ns += 86_400_000_000_000 - 1  # last ns of day
    return ns
