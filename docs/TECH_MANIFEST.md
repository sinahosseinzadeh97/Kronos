# Kronos — Technology Lock-In Manifest

> **This file is immutable after Phase 0.** Any changes require a new ADR and team-wide approval.

| Category | Technology | Version | Rationale |
|----------|-----------|---------|-----------|
| **Language (execution)** | C++ | C++20 (ISO 14882:2020) | Deterministic latency, zero-cost abstractions, direct hardware control. |
| **Language (research)** | Python | 3.12.x | Dominant quant research ecosystem; NumPy, pandas, scikit-learn interop. |
| **Compiler (primary)** | GCC | 13.x | Best codegen for x86-64 server workloads; superior auto-vectorization. |
| **Compiler (secondary)** | Clang | 16.x | Superior diagnostics; sanitizer support (ASan, TSan, UBSan). |
| **Build system** | CMake | ≥ 3.26 | Industry standard for C++ projects; presets, toolchain files, FetchContent. |
| **Serialization** | FlatBuffers | 24.3.25 | Zero-copy access; cross-language codegen; file_identifier type safety. (ADR-002) |
| **Tick storage** | ClickHouse | 24.3 LTS | Columnar compression; vectorized analytics; SQL interface; open-source. (ADR-004) |
| **IPC (hot path)** | POSIX shared memory | POSIX.1-2008 | Zero-copy, zero-syscall data path after mmap. (ADR-005) |
| **IPC (warm path)** | ZeroMQ (libzmq) | 4.3.x | Cross-machine signal delivery; pub/sub patterns. (ADR-005) |
| **Synchronization** | Lock-free SPSC ring buffer | Custom (C++20 atomics) | Wait-free progress; < 50 ns per hop. (ADR-006) |
| **Price representation** | int64 × 10⁸ | N/A | Exact decimal arithmetic; no floating-point contamination. (ADR-003) |
| **Timestamp representation** | uint64 nanoseconds | N/A | Nanosecond precision; Unix epoch; no chrono overhead on hot path. |
| **CI/CD** | GitHub Actions | N/A | Monorepo-native; matrix builds; self-hosted runner support. |
| **Container base** | Ubuntu | 24.04 LTS (Noble Numbat) | LTS stability; GCC 13 and Clang 16 available in default repos. |
| **Python formatter** | Black | 24.x | Deterministic formatting; zero configuration arguments. |
| **Python import sorter** | isort | 5.x | Black-compatible profile; deterministic import ordering. |
| **C++ formatter** | clang-format | 16.x | Matches Clang compiler version; Google base style with project overrides. |
| **Version control** | Git | ≥ 2.40 | Monorepo with path-based CI triggers. (ADR-001) |
| **Testing (C++)** | Google Test | 1.14.x | Industry standard; death tests; parameterized tests. |
| **Testing (Python)** | pytest | 8.x | Fixture system; parametrize; plugin ecosystem. |
| **Benchmarking (C++)** | Google Benchmark | 1.8.x | Nanosecond-resolution microbenchmarks; CI integration. |
