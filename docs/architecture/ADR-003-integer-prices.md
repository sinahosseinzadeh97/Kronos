# ADR-003: Integer Prices vs Floating Point

## Status: Accepted

## Context

Financial prices require exact decimal representation. A price of `100.05` must remain `100.05` after any arithmetic operation — not `100.04999999999999715782905694…` as IEEE 754 double-precision would store it.

The execution kernel performs price comparisons (order book level matching), P&L calculations, and risk limit checks on every tick. Floating-point comparison bugs in these paths cause real financial losses:
- Phantom fills from `>=` comparisons that should fail.
- Risk limits that appear satisfied but are off by an epsilon.
- P&L drift that compounds over thousands of trades.

## Options Considered

| Option | Pros | Cons |
|--------|------|------|
| **int64 scaled integers (× 10⁸)** | Exact decimal representation; deterministic comparison; no epsilon required; works natively in FlatBuffers `int64`; consistent across C++ and Python | Requires scale/unscale at system boundaries (display, external APIs); 10⁸ scale limits max representable price to ~92.2 billion (sufficient for all tradeable instruments); mental overhead when reading raw values |
| **IEEE 754 double** | Native hardware support; familiar to developers; no scaling logic | Non-exact decimal representation; comparison requires epsilon tolerance; P&L drift over time; different rounding between C++ and Python standard libraries |
| **Decimal128 / fixed-point library** | Exact arithmetic; arbitrary precision | No native FlatBuffers support (would require byte arrays); slower than int64 arithmetic; library dependency on hot path |
| **String-encoded decimals** | Perfectly exact; human-readable | Parsing overhead on every access; incompatible with zero-copy FlatBuffers access; absurd latency on hot path |

## Decision

**int64 scaled integers with a fixed multiplier of 10⁸.** Every price, quantity, and monetary value in the system is stored as `int64` where the true value equals `raw_value / 100_000_000`.

The scale factor of 10⁸ provides 8 decimal places of precision, which exceeds the precision of every major exchange (most use 2-8 decimal places). The range of `int64` (`±9.2 × 10¹⁸`) divided by 10⁸ gives a maximum representable value of `±92,233,720,368.54775807` — sufficient for any real-world instrument price.

Conversion to/from human-readable decimals occurs exclusively at system boundaries: display rendering, REST API responses, and external feed parsing. The hot path never touches floating-point arithmetic.

## Consequences

**Positive:**
- Price comparisons are exact: `bid >= ask` means exactly what it says.
- P&L calculations are reproducible across C++ and Python to the last cent.
- No epsilon-tolerance bugs in risk limit checks.
- FlatBuffers `int64` fields are natively supported with zero-copy access.
- Arithmetic operations (add, subtract, multiply-then-divide) use native CPU integer instructions — faster than FPU on most architectures.

**Negative:**
- Multiplication of two scaled values requires a division by the scale factor to normalize: `(a × b) / SCALE`. Careless multiplication without normalization causes integer overflow.
- Logging and debugging requires mental conversion or a helper function to display human-readable prices.
- External API integrations must convert at the boundary — a thin but mandatory translation layer.

## Date: 2026-04-22
