-- 03_create_corporate_actions.sql — ClickHouse corporate actions log
--
-- Tracks splits, dividends, mergers, ticker changes.
-- ALL ratios and amounts are Int64 (× 10^8). No Float anywhere.
-- recorded_at enables bi-temporal queries (when was this action recorded?).

CREATE DATABASE IF NOT EXISTS kronos;

CREATE TABLE IF NOT EXISTS kronos.corporate_actions
(
    instrument_id        UInt32                                                  CODEC(DoubleDelta, LZ4),
    action_type          Enum8('SPLIT' = 1, 'DIVIDEND' = 2,
                                'MERGER' = 3, 'TICKER_CHANGE' = 4)              CODEC(LZ4),
    effective_date       Date                                                    CODEC(DoubleDelta, LZ4),
    ratio_numerator      Int64                                                   CODEC(DoubleDelta, LZ4),    -- × 10^8
    ratio_denominator    Int64                                                   CODEC(DoubleDelta, LZ4),    -- × 10^8
    cash_amount          Int64                                                   CODEC(DoubleDelta, LZ4),    -- × 10^8
    recorded_at          DateTime64(9, 'UTC')                                    CODEC(DoubleDelta, LZ4)
)
ENGINE = MergeTree()
ORDER BY (instrument_id, effective_date)
SETTINGS index_granularity = 8192;
