"""
universe_builder.py — Survivorship-bias-free universe construction.

This module is the ONLY permitted way to construct a backtest universe.
Direct table queries are prohibited. All universe construction MUST
go through build_universe() with an explicit as_of_date.
"""

from __future__ import annotations

import logging
from datetime import date

import pandas as pd
from clickhouse_driver import Client as ClickHouseClient

from data.exceptions import UniverseAsOfError

logger = logging.getLogger(__name__)


def build_universe(
    as_of_date: date | None = None,
    ch_client: ClickHouseClient | None = None,
    ch_host: str = "localhost",
    ch_port: int = 9000,
    ch_database: str = "kronos",
    ch_user: str = "default",
    ch_password: str = "",
) -> pd.DataFrame:
    """Reconstruct the exact universe of tradeable instruments as of a given date.

    This function enforces survivorship-bias-free universe construction by
    including only instruments that were actively listed on as_of_date:
      - listed_date <= as_of_date
      - delisted_date IS NULL OR delisted_date > as_of_date

    Args:
        as_of_date: The historical date to reconstruct the universe for.
                    MUST be provided — raises UniverseAsOfError if None.
        ch_client:  Optional pre-existing ClickHouse client.
        ch_host:    ClickHouse host (default: localhost).
        ch_port:    ClickHouse native port (default: 9000).
        ch_database: ClickHouse database (default: kronos).
        ch_user:    ClickHouse user (default: default).
        ch_password: ClickHouse password (default: empty).

    Returns:
        pd.DataFrame with columns:
            instrument_id, ticker, exchange, asset_class, currency,
            lot_size, tick_size, listed_date, delisted_date, delist_reason

    Raises:
        UniverseAsOfError: If as_of_date is None.
    """
    if as_of_date is None:
        raise UniverseAsOfError()

    client = ch_client or ClickHouseClient(
        host=ch_host, port=ch_port, database=ch_database,
        user=ch_user, password=ch_password,
    )

    query = """
    SELECT
        instrument_id,
        ticker,
        exchange,
        asset_class,
        currency,
        lot_size,
        tick_size,
        listed_date,
        delisted_date,
        delist_reason
    FROM kronos.instruments FINAL
    WHERE listed_date <= %(as_of)s
      AND (delisted_date IS NULL OR delisted_date > %(as_of)s)
    ORDER BY instrument_id
    """

    rows = client.execute(query, {"as_of": as_of_date})

    columns = [
        "instrument_id", "ticker", "exchange", "asset_class", "currency",
        "lot_size", "tick_size", "listed_date", "delisted_date", "delist_reason",
    ]

    df = pd.DataFrame(rows, columns=columns)

    logger.info(
        "Universe as of %s: %d instruments", as_of_date, len(df),
    )

    return df
