# core/

C++ execution kernel — the hot path.

Contains:
- Order management system (OMS)
- Exchange connectivity / matching engine adapters
- Risk gateway (pre-trade checks)
- Lock-free SPSC ring buffer IPC primitives
- POSIX shared memory transport layer
- FlatBuffers-generated C++ headers (auto-generated, not committed)

Build system: CMake 3.26+, C++20, GCC 13 / Clang 16.
