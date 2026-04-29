# data/

Ingestion pipeline.

Contains:
- Market data normalizers (exchange-specific → canonical FlatBuffers format)
- Historical data loaders (CSV, binary, vendor-specific formats → ClickHouse)
- Real-time feed handlers (WebSocket, FIX, multicast)
- Schema migration scripts for ClickHouse

Data flow: Raw feeds → Normalizer → FlatBuffers → Shared Memory (live) / ClickHouse (historical).
