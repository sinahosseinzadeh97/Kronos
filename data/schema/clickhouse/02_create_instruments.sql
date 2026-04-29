-- 02_create_instruments.sql — ClickHouse instruments reference table
--
-- Full instrument history for survivorship-bias-free universe construction.
-- ReplacingMergeTree: re-inserting an instrument_id replaces the old row.
-- ALL sizes are Int64 (× 10^8). No Float anywhere.

CREATE DATABASE IF NOT EXISTS kronos;

CREATE TABLE IF NOT EXISTS kronos.instruments
(
    instrument_id     UInt32                  CODEC(DoubleDelta, LZ4),
    ticker            String                  CODEC(ZSTD(3)),
    exchange          String                  CODEC(ZSTD(3)),
    asset_class       String                  CODEC(ZSTD(3)),
    currency          String                  CODEC(ZSTD(3)),
    lot_size          Int64                   CODEC(DoubleDelta, LZ4),       -- × 10^8
    tick_size         Int64                   CODEC(DoubleDelta, LZ4),       -- × 10^8
    listed_date       Date                    CODEC(DoubleDelta, LZ4),
    delisted_date     Nullable(Date)          CODEC(ZSTD(3)),
    delist_reason     Nullable(String)        CODEC(ZSTD(3))
)
ENGINE = ReplacingMergeTree()
ORDER BY (instrument_id)
SETTINGS index_granularity = 8192;
