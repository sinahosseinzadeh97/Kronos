# benchmarks/

Latency regression suite.

Contains:
- Micro-benchmarks for critical-path components (ring buffer, order encoding, risk checks)
- End-to-end latency measurement (signal → order → fill acknowledgment)
- Baseline threshold definitions
- CI integration for benchmark-gated merges

All benchmarks run on dedicated bare-metal runners to avoid VM/container jitter.
