# ADR-004: ClickHouse vs KDB+/Q vs TimescaleDB for Tick Storage

## Status: Accepted

## Context

Kronos requires a tick store capable of:

1. **High write throughput** — ingesting millions of ticks per second across multiple instruments during market hours.
2. **Fast analytical queries** — backtesting requires scanning months of tick data with predicate pushdown (instrument, time range, side).
3. **Columnar compression** — tick data is highly repetitive (same instrument, sequential timestamps); compression ratios of 10-20× are expected.
4. **Operational simplicity** — the team is small; the database must be manageable without a dedicated DBA.
5. **Cost** — licensing costs must be proportional to the team size.

## Options Considered

| Option | Pros | Cons |
|--------|------|------|
| **ClickHouse** | Column-oriented; vectorized query engine; 10-30× compression on tick data; open-source (Apache 2.0); excellent time-series query performance; MergeTree engine handles insert-heavy workloads; strong community; SQL interface | Not a true time-series database (no built-in downsampling policies); eventual consistency on replicated clusters; limited UPDATE/DELETE support (acceptable for append-only tick data) |
| **KDB+/Q** | Purpose-built for tick data; nanosecond-native timestamps; in-memory query speed is unmatched; vector-oriented Q language is extremely concise for financial analytics | Proprietary license ($$$); Q language has a steep learning curve; small talent pool; vendor lock-in; limited cloud-native deployment options |
| **TimescaleDB** | Full PostgreSQL compatibility; mature ecosystem; hypertables with automatic partitioning; continuous aggregates for downsampling | Row-oriented storage under the hood (PostgreSQL); compression is bolt-on (columnstore chunks); write throughput lower than ClickHouse for high-cardinality inserts; full ACID overhead unnecessary for append-only tick data |
| **QuestDB** | Column-oriented; SQL interface; designed for time-series; fast ingestion via ILP | Smaller community; less mature replication; fewer integrations |
| **Apache Druid** | Real-time + batch ingestion; sub-second OLAP queries | Complex architecture (multiple node types); operationally heavy for a small team; over-engineered for pure tick storage |

## Decision

**ClickHouse.** The combination of columnar storage, vectorized execution, and exceptional compression makes ClickHouse the optimal choice for tick data at Kronos's scale.

Tick data is append-only and never updated — ClickHouse's lack of efficient UPDATE/DELETE is irrelevant. The MergeTree engine's LSM-tree-like insert path handles burst writes during market open without back-pressure. Backtesting queries scanning billions of ticks benefit from ClickHouse's vectorized execution and predicate pushdown to the column level.

The SQL interface lowers the barrier for research analysts who need ad-hoc queries without learning Q or a proprietary DSL.

## Consequences

**Positive:**
- Tick data compression ratios of 15-25× reduce storage costs significantly.
- Backtesting queries over months of tick data complete in seconds, not minutes.
- Open-source license eliminates per-core licensing costs that would scale with compute.
- SQL interface enables research analysts to query tick data directly without C++ or Q expertise.
- ClickHouse Cloud offers a managed option for reduced operational burden.

**Negative:**
- No native nanosecond timestamp type — timestamps are stored as `UInt64` (nanos since epoch), consistent with our FlatBuffers schema but requiring explicit casting in queries.
- Replication is eventually consistent — not a concern for historical tick data but requires care if used for live position tracking (we use shared memory for that instead).
- Lack of UPDATE/DELETE means corrections require rewriting entire partitions — acceptable given the append-only nature of market data.

## Date: 2026-04-22
