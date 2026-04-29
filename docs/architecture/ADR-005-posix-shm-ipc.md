# ADR-005: POSIX Shared Memory vs ZeroMQ vs gRPC for IPC

## Status: Accepted

## Context

The Kronos architecture requires inter-process communication between:

1. **Data ingestion → Execution kernel** (market data delivery, hot path)
2. **Execution kernel → Risk gateway** (pre-trade risk checks, hot path)
3. **Research layer → Execution kernel** (signal delivery, warm path)
4. **All components → Tick store** (persistence, cold path)

The hot path (paths 1 and 2) has a latency budget of < 1 µs per hop. Any serialization, system call overhead, or kernel-mode transition on this path directly increases time-to-market for order placement.

## Options Considered

| Option | Pros | Cons |
|--------|------|------|
| **POSIX shared memory (`shm_open` + `mmap`)** | Zero-copy: reader accesses writer's memory directly; no system calls on read/write (after initial mmap); no kernel involvement on the data path; latency < 100 ns per read; works perfectly with FlatBuffers (write buffer directly into shm region) | Single-machine only; requires careful synchronization (lock-free primitives); no built-in pub/sub or routing; crash recovery requires explicit cleanup of shm segments; security relies on filesystem permissions |
| **ZeroMQ (libzmq)** | Pub/sub, request/reply, and push/pull patterns built-in; cross-machine capable; message framing; mature library | Copies message data at least once (into zmq buffer); kernel involvement on every send/recv (socket syscalls); median latency 5-15 µs per message; context switching overhead |
| **gRPC** | Strong IDL (Protobuf); streaming support; cross-language; load balancing; TLS built-in | Requires full Protobuf serialization/deserialization; HTTP/2 framing overhead; latency 50-500 µs per call; thread pool contention; completely unsuitable for hot-path trading |
| **Unix domain sockets** | Cross-process on same machine; standard POSIX; reliable delivery | Kernel involvement on every read/write; copy from user space to kernel buffer and back; latency 2-5 µs |
| **DPDK / kernel bypass** | Absolute lowest latency (< 50 ns); bypasses entire kernel network stack | Requires dedicated NICs; complex setup; single-machine IPC doesn't need network bypass; over-engineered for process-to-process communication |

## Decision

**POSIX shared memory (`shm_open` + `mmap`)** for hot-path IPC (market data delivery, risk checks). ZeroMQ reserved as a fallback for warm-path communication (signal delivery from Python research to C++ kernel) where cross-machine capability may be needed in future phases.

The architecture uses a lock-free SPSC ring buffer (see ADR-006) laid out in a POSIX shared memory segment. The data ingestion process writes FlatBuffer-encoded market data directly into the ring buffer; the execution kernel reads it with zero copies and zero system calls.

For the persistence path (all components → ClickHouse), a separate batching writer reads from the ring buffer and issues bulk inserts — this is off the critical path.

## Consequences

**Positive:**
- Hot-path IPC latency < 100 ns (measured: memory fence + cache-line read).
- Zero copies: the FlatBuffer written by the producer is the exact memory read by the consumer.
- No kernel involvement after initial `mmap` — eliminates syscall jitter.
- No serialization overhead: FlatBuffers are written directly into the shared memory region.
- Simple failure model: if a producer crashes, the consumer detects staleness via a heartbeat field in the ring buffer header.

**Negative:**
- Single-machine constraint: all hot-path components must run on the same physical server. This is acceptable (and desirable) for latency-sensitive trading.
- Shared memory segments persist after process exit — requires explicit cleanup (`shm_unlink`) in shutdown handlers and a startup sweep.
- Debugging is harder: standard tools (tcpdump, wireshark) cannot inspect shared memory traffic. Custom tooling is required.
- Security model is coarse: any process with filesystem access to `/dev/shm/kronos-*` can read the data.

## Date: 2026-04-22
