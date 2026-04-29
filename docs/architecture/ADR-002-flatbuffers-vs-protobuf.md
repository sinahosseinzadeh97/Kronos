# ADR-002: FlatBuffers vs Protobuf vs Custom Binary

## Status: Accepted

## Context

Kronos requires a serialization format shared between C++ (execution kernel) and Python (research layer). The format must satisfy:

1. **Zero-copy reads** — the hot path cannot afford deserialization overhead.
2. **Cross-language parity** — identical wire format consumed by both C++ and Python.
3. **Schema evolution** — fields can be added without breaking existing consumers.
4. **No floating-point types** — all prices are integer-scaled; the IDL must enforce this at the schema level.
5. **Deterministic layout** — byte-level reproducibility for hashing and deduplication.

## Options Considered

| Option | Pros | Cons |
|--------|------|------|
| **FlatBuffers** | Zero-copy access (no unpacking); zero allocation on read; C++ and Python code generators; `file_identifier` for type safety; schema evolution via field addition; struct types for fixed-layout data | Smaller ecosystem than Protobuf; less tooling for reflection; learning curve for buffer builders |
| **Protocol Buffers (proto3)** | Massive ecosystem; excellent tooling; gRPC integration; well-understood schema evolution | Requires deserialization (decode step); variable-length encoding adds branch mispredictions on hot path; no zero-copy access to nested fields |
| **Cap'n Proto** | Zero-copy like FlatBuffers; RPC layer built-in; time-travel RPC | Smaller community than both alternatives; Python support is less mature; arena allocator model is more complex |
| **Custom binary format** | Maximum control; optimal layout for specific access patterns | No schema evolution; no cross-language code generation; maintenance burden is permanent; bug surface is unbounded |
| **SBE (Simple Binary Encoding)** | Designed for financial messaging; fixed-size fields; very low latency | Limited language support; no schema evolution; FIX-centric assumptions may not fit all use cases |

## Decision

**FlatBuffers.** The zero-copy access pattern eliminates deserialization from the hot path entirely. A FlatBuffer can be written into shared memory by the data ingestion layer and read directly by the C++ execution kernel without a single memory allocation or copy.

The `file_identifier` feature provides type-safety at the binary level — a buffer tagged `MKDT` cannot be accidentally interpreted as an `ORDR` message. Schema evolution is supported via optional field addition with defaults.

## Consequences

**Positive:**
- Market data written to shared memory is readable by both C++ and Python with zero deserialization.
- Schema changes (adding fields) are backward-compatible by default.
- Code generation ensures C++ and Python always agree on wire format.
- `struct` types (e.g., `L2Level`, `InstrumentId`) have guaranteed fixed layout, enabling direct memory-mapped access.

**Negative:**
- FlatBuffer builders (write path) require explicit field-by-field construction — more verbose than Protobuf's generated setters.
- Ecosystem tooling (schema registries, reflection libraries) is less mature than Protobuf.
- Team members unfamiliar with FlatBuffers face a learning curve on buffer construction patterns.

## Date: 2026-04-22
