# schemas/

FlatBuffers IDL — the single source of truth for all data contracts.

Every struct and table defined here is compiled to both C++ headers and Python modules.
There is no other schema definition anywhere in the repository.

## Files

| File              | Contents                                  |
|-------------------|-------------------------------------------|
| `market_data.fbs` | Tick, L2Level, BookSnapshot               |
| `orders.fbs`      | Order, OrderAck, OrderCancel              |
| `fills.fbs`       | Fill, QueuePositionEstimate               |
| `signals.fbs`     | SignalEvent, RegimeState                  |
| `risk.fbs`        | RiskLimits, PositionSnapshot              |
| `common.fbs`      | Shared enums (Side, InstrumentType, etc.) |

## Rules

1. **No `float` or `double`** — all prices are `int64` (price × 10⁸).
2. **All timestamps** are `uint64` nanoseconds since Unix epoch.
3. Every root table has a `schema_version` field.
4. Every schema file declares a `file_identifier`.
