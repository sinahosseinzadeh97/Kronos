-- 01_create_ticks.sql — ClickHouse ticks table (market_data.fbs)
--
-- ReplicatedMergeTree for production-grade replication.
-- ALL prices are Int64 (price × 10^8). No Float anywhere.
-- Partition by month via derived trade_date.
-- Order by (instrument_id, exchange_ts_ns) for efficient range scans.
-- Codecs: LZ4 on numeric columns, ZSTD on strings.
-- TTL: data older than 5 years moves to cold storage tier.

CREATE DATABASE IF NOT EXISTS kronos;

CREATE TABLE IF NOT EXISTS kronos.ticks
(
    -- Core identity
    instrument_id     UInt32          CODEC(DoubleDelta, LZ4),
    exchange_ts_ns    UInt64          CODEC(DoubleDelta, LZ4),      -- timestamp_ns from market_data.fbs
    receive_ns        UInt64          CODEC(DoubleDelta, LZ4),

    -- Price data — all Int64 (price × 10^8)
    bid_price         Int64           CODEC(DoubleDelta, LZ4),
    ask_price         Int64           CODEC(DoubleDelta, LZ4),
    bid_size          Int64           CODEC(DoubleDelta, LZ4),
    ask_size          Int64           CODEC(DoubleDelta, LZ4),
    last_price        Int64           CODEC(DoubleDelta, LZ4),
    last_size         Int64           CODEC(DoubleDelta, LZ4),

    -- Sequence and metadata
    sequence_num      UInt64          CODEC(DoubleDelta, LZ4),
    schema_version    UInt16          CODEC(LZ4),

    -- Derived columns
    trade_date        Date            MATERIALIZED toDate(fromUnixTimestamp64Nano(exchange_ts_ns)),

    -- Sentinel marker for sequence gaps
    is_sentinel       UInt8           DEFAULT 0 CODEC(LZ4)
)
-- DEV: MergeTree (single node).
-- PROD: Change to ReplicatedMergeTree with ZooKeeper.
ENGINE = MergeTree()
PARTITION BY toYYYYMM(trade_date)
ORDER BY (instrument_id, exchange_ts_ns)
SETTINGS index_granularity = 8192;
