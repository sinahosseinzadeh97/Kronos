# ADR-006: Lock-Free SPSC Ring Buffer vs Mutex-Based Queue

## Status: Accepted

## Context

The POSIX shared memory IPC layer (ADR-005) requires a synchronization mechanism between the producer (data ingestion) and consumer (execution kernel). The data flow is strictly **single-producer, single-consumer (SPSC)** — one process writes market data, one process reads it.

The synchronization mechanism must:

1. **Never block the producer** — market data arrives continuously; a blocked producer means dropped ticks.
2. **Never block the consumer** — the execution kernel must process ticks with deterministic latency; mutex contention introduces unbounded wait times.
3. **Avoid kernel involvement** — no futex syscalls, no context switches.
4. **Be cache-friendly** — producer and consumer should not contend on the same cache line (false sharing).

## Options Considered

| Option | Pros | Cons |
|--------|------|------|
| **Lock-free SPSC ring buffer** | Wait-free for both producer and consumer (no CAS loops, only atomic loads/stores with acquire/release semantics); no kernel involvement; deterministic latency; cache-line-aligned head/tail pointers eliminate false sharing; proven pattern (Disruptor, LMAX, Aeron) | Fixed capacity (must be sized at startup); requires power-of-2 sizing for efficient modulo via bitmask; producer must handle "buffer full" (drop or block policy); correctness requires careful memory ordering |
| **Mutex-based bounded queue** | Simple to implement; familiar to all developers; flexible sizing | Mutex acquisition involves kernel futex on contention; priority inversion possible; latency spikes of 10-100 µs on contention; jitter is unbounded under load |
| **Lock-free MPSC queue (multiple producer, single consumer)** | Supports multiple producers | CAS retry loops add latency under contention; more complex than SPSC; SPSC is sufficient for our architecture |
| **Condition variable + mutex** | Efficient sleeping when queue is empty (saves CPU) | Kernel involvement on every wait/signal; latency spike on wake-up (1-10 µs); unsuitable for hot path where the consumer should spin-wait |
| **io_uring** | Async I/O with kernel bypass for some operations | Designed for I/O, not memory-based IPC; adds complexity without benefit for shm-based communication |

## Decision

**Lock-free SPSC ring buffer** with the following design:

- **Capacity**: Power-of-2 number of slots (e.g., 65536 = 2¹⁶). Index modulo via bitmask (`index & (capacity - 1)`).
- **Memory layout**: Head pointer (producer-owned) and tail pointer (consumer-owned) are each on their own cache line (64 bytes apart) to eliminate false sharing.
- **Memory ordering**: Producer uses `std::memory_order_release` when advancing head; consumer uses `std::memory_order_acquire` when reading head. No sequential consistency (`seq_cst`) anywhere — it is unnecessarily expensive.
- **Slot format**: Each slot is a fixed-size region large enough to hold the largest FlatBuffer message, padded to cache-line alignment.
- **Overflow policy**: Producer drops the oldest unread message (overwrites) and increments a `dropped_count` atomic counter. The consumer detects drops via sequence number gaps in the FlatBuffer payload.

This design guarantees:
- **Wait-free** progress for both producer and consumer (no CAS loops, no retries).
- **Zero kernel involvement** (no syscalls, no futex).
- **Deterministic latency** — bounded by a single cache-line read (L1 hit: ~1 ns, L3 hit: ~10 ns, cross-socket: ~40 ns).

## Consequences

**Positive:**
- Tick-to-execution latency contribution from the IPC layer is < 50 ns (single cache-line read + atomic load).
- No priority inversion, no deadlocks, no livelock — the system is wait-free.
- False sharing is eliminated by design (head and tail on separate cache lines).
- The ring buffer can be placed directly in a POSIX shared memory segment — no additional allocation.
- Overflow is handled gracefully: dropped ticks are counted and detectable via sequence gaps.

**Negative:**
- Fixed capacity must be chosen at startup. Under-sizing causes drops; over-sizing wastes memory (each slot is cache-line-aligned, so 65536 slots × 256 bytes/slot = 16 MB).
- Correctness depends on memory ordering guarantees — bugs in acquire/release pairing are subtle and may only manifest under high contention on specific architectures (e.g., ARM).
- The consumer must spin-wait (busy loop) when the buffer is empty, consuming CPU even during idle periods. A hybrid approach (spin for N iterations, then yield) can mitigate this at the cost of worst-case wake-up latency.
- The drop-on-overflow policy means the system silently loses data under extreme load — monitoring of `dropped_count` is mandatory.

## Date: 2026-04-22
