"""
tick_ingestor.py — High-throughput tick ingestion from SPSC ring buffer to ClickHouse.

Reads ParsedTick structs from shared memory (matching core/include/ipc/spsc_ring.hpp
layout and core/include/network/md_receiver.hpp ParsedTick struct).

Performance targets:
  - 5M ticks/sec sustained throughput.
  - Batch size: 10,000 ticks.
  - Flush interval: 100ms max latency.

On sequence gap: logs gap, inserts a sentinel row, continues.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import mmap
import os
import struct
import time
from dataclasses import dataclass, field

from clickhouse_driver import Client as ClickHouseClient

from data.exceptions import SequenceGapError

logger = logging.getLogger(__name__)

# ═══════════════════════════════════════════════════════════════════
# ParsedTick layout — must match md_receiver.hpp exactly.
#
# struct ParsedTick {
#     uint64_t timestamp_ns;    // 8 bytes
#     uint64_t receive_ns;      // 8 bytes
#     int64_t  bid_price;       // 8 bytes
#     int64_t  ask_price;       // 8 bytes
#     int64_t  bid_size;        // 8 bytes
#     int64_t  ask_size;        // 8 bytes
#     int64_t  last_price;      // 8 bytes
#     int64_t  last_size;       // 8 bytes
#     uint64_t sequence_num;    // 8 bytes
#     uint32_t instrument_id;   // 4 bytes
#     uint32_t _padding;        // 4 bytes
# };                            // Total: 80 bytes
# ═══════════════════════════════════════════════════════════════════

PARSED_TICK_FORMAT = "<QQqqqqqqQII"  # little-endian
PARSED_TICK_SIZE = struct.calcsize(PARSED_TICK_FORMAT)  # 80 bytes
assert PARSED_TICK_SIZE == 80, f"ParsedTick size mismatch: expected 80, got {PARSED_TICK_SIZE}"

# Cache line size (must match spsc_ring.hpp alignas(64))
CACHE_LINE = 64

# SPSC ring layout in shared memory:
# [head: 64 bytes (atomic<size_t> + padding)]
# [tail: 64 bytes (atomic<size_t> + padding)]
# [buffer: Capacity * sizeof(T) bytes, 64-byte aligned]
SPSC_HEAD_OFFSET = 0
SPSC_TAIL_OFFSET = CACHE_LINE  # 64
SPSC_BUFFER_OFFSET = 2 * CACHE_LINE  # 128

# Default ring capacity (must match the C++ template instantiation)
DEFAULT_RING_CAPACITY = 1 << 20  # 1,048,576 slots (must be power of 2)

# Batch parameters
BATCH_SIZE = 10_000
FLUSH_INTERVAL_S = 0.100  # 100ms


@dataclass
class TickIngestorConfig:
    """Configuration for the tick ingestor."""

    # Shared memory
    shm_name: str = "kronos_tick_ring"
    ring_capacity: int = DEFAULT_RING_CAPACITY

    # ClickHouse connection
    ch_host: str = "localhost"
    ch_port: int = 9000
    ch_database: str = "kronos"
    ch_user: str = "default"
    ch_password: str = ""

    # Batching
    batch_size: int = BATCH_SIZE
    flush_interval_s: float = FLUSH_INTERVAL_S


@dataclass
class _IngestorState:
    """Mutable state tracked during ingestion."""

    # Per-instrument expected sequence numbers for gap detection
    expected_sequences: dict[int, int] = field(default_factory=dict)

    # Current batch accumulator
    batch: list[tuple] = field(default_factory=list)

    # Metrics
    total_ingested: int = 0
    total_gaps: int = 0
    total_sentinel: int = 0
    last_flush_time: float = 0.0


class TickIngestor:
    """Reads ParsedTick structs from SPSC shared memory ring buffer
    and batch-inserts into ClickHouse."""

    def __init__(self, config: TickIngestorConfig | None = None):
        self.config = config or TickIngestorConfig()
        self._state = _IngestorState()
        self._ch_client: ClickHouseClient | None = None
        self._shm_fd: int | None = None
        self._mmap: mmap.mmap | None = None
        self._running = False
        self._ring_mask = self.config.ring_capacity - 1
        self._use_synthetic: bool = False

        assert (
            self.config.ring_capacity & self._ring_mask
        ) == 0, "ring_capacity must be power of 2"

    # ───────────────────────────────────────────────────────────
    # Lifecycle
    # ───────────────────────────────────────────────────────────

    def connect(self) -> None:
        """Open ClickHouse connection and map shared memory."""
        self._ch_client = ClickHouseClient(
            host=self.config.ch_host,
            port=self.config.ch_port,
            database=self.config.ch_database,
            user=self.config.ch_user,
            password=self.config.ch_password,
            settings={"input_format_allow_errors_num": 0},
        )

        dev_mode = os.environ.get("KRONOS_ENV", "production") != "production"

        if dev_mode:
            # In dev mode, skip shared memory and use a synthetic
            # tick generator instead.
            self._use_synthetic = True
            logger.info(
                "[DEV MODE] Shared memory unavailable. "
                "Using synthetic tick generator."
            )
            self._state.last_flush_time = time.monotonic()
            return

        # Open POSIX shared memory.
        shm_path = f"/dev/shm/{self.config.shm_name}"
        total_size = (
            SPSC_BUFFER_OFFSET + self.config.ring_capacity * PARSED_TICK_SIZE
        )
        self._shm_fd = os.open(shm_path, os.O_RDONLY)
        self._mmap = mmap.mmap(
            self._shm_fd, total_size, mmap.MAP_SHARED, mmap.PROT_READ
        )
        self._state.last_flush_time = time.monotonic()
        logger.info(
            "TickIngestor connected — CH=%s:%d, SHM=%s, capacity=%d",
            self.config.ch_host,
            self.config.ch_port,
            shm_path,
            self.config.ring_capacity,
        )

    def close(self) -> None:
        """Flush remaining batch and release resources."""
        if self._state.batch:
            self._flush_batch()
        if self._mmap:
            self._mmap.close()
            self._mmap = None
        if self._shm_fd is not None:
            os.close(self._shm_fd)
            self._shm_fd = None
        if self._ch_client:
            self._ch_client.disconnect()
            self._ch_client = None
        logger.info(
            "TickIngestor closed — total_ingested=%d, total_gaps=%d",
            self._state.total_ingested,
            self._state.total_gaps,
        )

    # ───────────────────────────────────────────────────────────
    # Shared memory read helpers
    # ───────────────────────────────────────────────────────────

    def _read_head(self) -> int:
        """Read producer head index (atomic<size_t> at offset 0)."""
        raw = self._mmap[SPSC_HEAD_OFFSET : SPSC_HEAD_OFFSET + 8]
        return struct.unpack("<Q", raw)[0]

    def _read_tail(self) -> int:
        """Read consumer tail index (atomic<size_t> at offset 64)."""
        raw = self._mmap[SPSC_TAIL_OFFSET : SPSC_TAIL_OFFSET + 8]
        return struct.unpack("<Q", raw)[0]

    def _read_tick(self, index: int) -> tuple:
        """Read one ParsedTick from the ring buffer at the given index."""
        offset = SPSC_BUFFER_OFFSET + (index & self._ring_mask) * PARSED_TICK_SIZE
        raw = self._mmap[offset : offset + PARSED_TICK_SIZE]
        return struct.unpack(PARSED_TICK_FORMAT, raw)

    # ───────────────────────────────────────────────────────────
    # Tick processing
    # ───────────────────────────────────────────────────────────

    def _process_tick(self, raw: tuple) -> None:
        """Process one ParsedTick: check sequence, accumulate batch."""
        (
            timestamp_ns,
            receive_ns,
            bid_price,
            ask_price,
            bid_size,
            ask_size,
            last_price,
            last_size,
            sequence_num,
            instrument_id,
            _padding,
        ) = raw

        # Sequence gap detection
        expected = self._state.expected_sequences.get(instrument_id)
        if expected is not None and sequence_num != expected:
            gap = SequenceGapError(instrument_id, expected, sequence_num)
            logger.warning(str(gap))
            self._state.total_gaps += 1

            # Insert sentinel row for the gap
            sentinel = (
                instrument_id,
                timestamp_ns,
                receive_ns,
                0, 0, 0, 0, 0, 0,  # zeroed prices
                sequence_num,
                1,  # schema_version
                1,  # is_sentinel = true
            )
            self._state.batch.append(sentinel)
            self._state.total_sentinel += 1

        self._state.expected_sequences[instrument_id] = sequence_num + 1

        # Append normal tick
        row = (
            instrument_id,
            timestamp_ns,
            receive_ns,
            bid_price,
            ask_price,
            bid_size,
            ask_size,
            last_price,
            last_size,
            sequence_num,
            1,  # schema_version
            0,  # is_sentinel = false
        )
        self._state.batch.append(row)

    def _flush_batch(self) -> None:
        """Flush the accumulated batch to ClickHouse."""
        if not self._state.batch:
            return

        batch = self._state.batch
        self._state.batch = []

        try:
            self._ch_client.execute(
                """INSERT INTO kronos.ticks (
                    instrument_id, exchange_ts_ns, receive_ns,
                    bid_price, ask_price, bid_size, ask_size,
                    last_price, last_size, sequence_num,
                    schema_version, is_sentinel
                ) VALUES""",
                batch,
                types_check=True,
            )
            self._state.total_ingested += len(batch)
            self._state.last_flush_time = time.monotonic()
        except Exception:
            logger.exception(
                "ClickHouse insert failed — %d rows lost", len(batch)
            )
            raise

    # ───────────────────────────────────────────────────────────
    # Synthetic tick generator (dev mode only)
    # ───────────────────────────────────────────────────────────

    def _generate_synthetic_tick(self) -> dict:
        """Generates a fake tick for dev/testing purposes."""
        import random
        return {
            "instrument_id": random.randint(1, 10),
            "exchange_ts_ns": time.time_ns(),
            "bid_price": 15000000000 + random.randint(-100000000, 100000000),
            "ask_price": 15001000000 + random.randint(-100000000, 100000000),
            "bid_size": random.randint(100, 10000),
            "ask_size": random.randint(100, 10000),
            "last_price": 15000500000,
            "last_size": random.randint(1, 500),
            "sequence_num": int(time.time_ns()),
            "schema_version": 1,
            "is_sentinel": 0,
        }

    # ───────────────────────────────────────────────────────────
    # Main ingestion loop
    # ───────────────────────────────────────────────────────────

    async def run(self) -> None:
        """Main async ingestion loop. Polls the SPSC ring,
        batches ticks, flushes every batch_size or flush_interval."""
        self._running = True
        logger.info("TickIngestor run loop started")

        if self._use_synthetic:
            # ── Synthetic tick loop (dev mode) ───────────────────────────
            _synthetic_count = 0
            while self._running:
                tick = self._generate_synthetic_tick()
                row = (
                    tick["instrument_id"],
                    tick["exchange_ts_ns"],
                    tick["exchange_ts_ns"],   # receive_ns == exchange_ts_ns in dev
                    tick["bid_price"],
                    tick["ask_price"],
                    tick["bid_size"],
                    tick["ask_size"],
                    tick["last_price"],
                    tick["last_size"],
                    tick["sequence_num"],
                    tick["schema_version"],
                    tick["is_sentinel"],
                )
                self._state.batch.append(row)
                _synthetic_count += 1

                if _synthetic_count % 1000 == 0:
                    logger.info(
                        "[DEV MODE] Synthetic ticks generated: %d",
                        _synthetic_count,
                    )

                # Flush on batch size
                if len(self._state.batch) >= self.config.batch_size:
                    self._flush_batch()

                # Time-based flush
                elapsed = time.monotonic() - self._state.last_flush_time
                if elapsed >= self.config.flush_interval_s and self._state.batch:
                    self._flush_batch()

                await asyncio.sleep(0.000_050)  # 50µs spin-yield
            return

        # ── Production: read from SPSC ring ──────────────────────────────
        while self._running:
            head = self._read_head()
            tail = self._read_tail()

            if tail == head:
                # Ring empty — check if we need a time-based flush
                elapsed = time.monotonic() - self._state.last_flush_time
                if elapsed >= self.config.flush_interval_s and self._state.batch:
                    self._flush_batch()
                await asyncio.sleep(0.000_050)  # 50µs spin-yield
                continue

            # Drain available ticks
            while tail != head:
                raw = self._read_tick(tail)
                self._process_tick(raw)
                tail = (tail + 1) & self._ring_mask

                # Flush on batch size
                if len(self._state.batch) >= self.config.batch_size:
                    self._flush_batch()

            # Time-based flush for partial batches
            elapsed = time.monotonic() - self._state.last_flush_time
            if elapsed >= self.config.flush_interval_s and self._state.batch:
                self._flush_batch()

    def stop(self) -> None:
        """Signal the run loop to stop."""
        self._running = False
        logger.info("TickIngestor stop requested")


# ═══════════════════════════════════════════════════════════════════
# Entry point
# ═══════════════════════════════════════════════════════════════════

def main() -> None:
    """CLI entry point for the tick ingestor."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    config = TickIngestorConfig(
        shm_name=os.environ.get("KRONOS_SHM_NAME", "kronos_tick_ring"),
        ring_capacity=int(os.environ.get("KRONOS_RING_CAPACITY", str(DEFAULT_RING_CAPACITY))),
        ch_host=os.environ.get("KRONOS_CH_HOST", "localhost"),
        ch_port=int(os.environ.get("KRONOS_CH_PORT", "9000")),
        ch_database=os.environ.get("KRONOS_CH_DATABASE", "kronos"),
        ch_user=os.environ.get("KRONOS_CH_USER", "default"),
        ch_password=os.environ.get("KRONOS_CH_PASSWORD", ""),
        batch_size=int(os.environ.get("KRONOS_BATCH_SIZE", str(BATCH_SIZE))),
        flush_interval_s=float(os.environ.get("KRONOS_FLUSH_INTERVAL_S", str(FLUSH_INTERVAL_S))),
    )

    ingestor = TickIngestor(config)
    ingestor.connect()
    try:
        asyncio.run(ingestor.run())
    except KeyboardInterrupt:
        logger.info("Interrupted — shutting down")
    finally:
        ingestor.close()


if __name__ == "__main__":
    main()
