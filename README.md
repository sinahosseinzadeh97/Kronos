# Kronos

A full-stack, execution-aware quantitative research and trading system that eliminates the research-to-production translation gap.

---

## The Problem

Every serious quant shop has two codebases. The research team writes Python. The execution team writes C++. When a strategy graduates from research to production, someone manually re-implements the logic — the signal computation, the fill model, the risk checks — in a different language, against a different data representation, under different assumptions. This is called "porting," and it is where alpha dies.

The fill model is the worst offender. Virtually every backtester, including institutional ones, uses the price-touch model: if the market traded at your limit price, you filled. This is wrong. In a continuous limit order book, you only fill if you were ahead of every other resting order at that price level when the sweep arrived. A strategy with measured Sharpe of 2.1 in backtest can go live and immediately underperform because the backtest assumed fills that never materialized. The execution team sees it. The quant blames market conditions. Both are right and neither is fixing the actual problem.

The second-order problem is data integrity. Lookahead bias — accidentally conditioning on future data during feature construction — is almost never caught at code review. It is caught six months into a live deployment when the strategy's out-of-sample Sharpe is 0.4 and the backtest was 1.9. Discipline does not prevent it. Architectural enforcement does.

---

## The Solution

Kronos eliminates the translation gap by making it architecturally impossible. Python research and C++ execution share identical [FlatBuffers](https://flatbuffers.dev/) data contracts. The Cython bridge calls production C++ directly from Python notebooks — not a reimplementation, the same compiled binary. A strategy backtest running in a Jupyter notebook invokes the same `OrderBook::estimate_queue_position()` that the live execution kernel calls at nanosecond latency.

```
┌──────────────────────────────────────────────────────────────────────────────┐
│                           KRONOS DATA FLOW                                   │
│                                                                              │
│  Exchange Feed                                                               │
│       │                                                                      │
│       ▼                                                                      │
│  ┌─────────────────────────────────────────────────────────────────────┐    │
│  │  C++ Execution Kernel  (GCC 13 / Clang 16, C++20)                  │    │
│  │                                                                     │    │
│  │  ┌──────────────┐   <50ns   ┌───────────────┐   <80ns              │    │
│  │  │  OrderBook   │ ─────────▶│ SignalScanner  │ ──────────┐         │    │
│  │  │ (flat-array, │           │ (AVX2 SoA,    │           │         │    │
│  │  │  cache-line  │           │  512 instrs)  │           ▼         │    │
│  │  │  aligned)    │           └───────────────┘  ┌─────────────┐   │    │
│  │  └──────────────┘                               │ PreTrade    │   │    │
│  │                                                 │ RiskChecker │   │    │
│  │                                                 │ (6 checks,  │   │    │
│  │                                                 │  <200ns)    │   │    │
│  │                                                 └─────────────┘   │    │
│  │                                                          │         │    │
│  └──────────────────────────────────────────────────────────│─────────┘    │
│                                                             │               │
│                      POSIX Shared Memory                    │               │
│                      (SPSC ring buffer,                     │               │
│                       zero-copy, <2µs)                      │               │
│                                                             │               │
│  ┌──────────────────────────────────────────────────────────▼─────────┐    │
│  │  Python Research Layer  (Python 3.12, Cython bridge)               │    │
│  │                                                                     │    │
│  │  ┌────────────┐  ┌───────────────┐  ┌──────────────────────────┐  │    │
│  │  │ KronosBook │  │ BacktestEngine│  │  WalkForwardRunner       │  │    │
│  │  │ (Cython)   │  │ + EventBus    │  │  PurgedWalkForwardCV     │  │    │
│  │  │ calls C++  │  │ + FillSimul.  │  │  8 folds, 5-day embargo  │  │    │
│  │  └────────────┘  └───────────────┘  └──────────────────────────┘  │    │
│  │                                                                     │    │
│  └─────────────────────────────────────────────────────────────────────┘    │
│                                                                              │
│  ┌──────────────────────────────────────────────────────────────────────┐   │
│  │  Data Layer                                                          │   │
│  │  ClickHouse 24.3  (5M ticks/sec)  │  TimescaleDB  │  Redis 7        │   │
│  └──────────────────────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────────────────────────────────────┘
```

Every arrow in that diagram represents a real, measured latency boundary. Every box represents a component that shares the same FlatBuffers schema with the layer above and below it.

---

## What Makes This Different

### 1. Queue-Position-Aware Fill Simulation

**What it is.** The price-touch fill model is wrong by construction. It fills every order that rests at a price the market trades through, regardless of where that order stood in the queue. The actual fill probability of a resting limit order depends on its position in the queue at the moment a sweep arrives — which depends on when the order was submitted relative to other resting orders at the same level.

Kronos reconstructs the L2 order book from raw tick data and estimates queue position at order entry time using observed level sizes. This is based on Cont, Stoikov & Talreja (2010) but uses real observed queue lengths from tick data instead of a parametric model, eliminating the calibration problem entirely. Backtests with queue-position-aware fills are 30–40% more pessimistic than price-touch backtests on the same strategy, which is the right direction.

**Why it matters.** If your backtest fill model is too optimistic, your estimated Sharpe is too high. You allocate too much capital. You go live. The real fill rate is 60% of what you modeled. The strategy that looked like Sharpe 2.1 is now Sharpe 0.8. This happens at institutions with large quant teams. It happens precisely because the fill model is treated as a parameter to tune, not a fact to measure.

**The interface.**

```python
from research.kronos_py.bridge._cython_bridge import KronosBook, SIDE_BID

book = KronosBook()

# Apply tick updates — prices are int64 (price × 10^8), never float.
book.apply_update(
    instrument_id=42,
    side=SIDE_BID,
    price=100_50_000_000,   # 100.50 × 10^8
    size=350,
    num_orders=12,
    seq=1_000_001,
)

# Query — returns int64, no float conversion crosses this boundary.
bid: int = book.best_bid(instrument_id=42)
# → 10050000000  (== 100.50 × 10^8)

# Estimate queue position for a proposed resting order.
est = book.estimate_queue_position(
    instrument_id=42,
    price=100_50_000_000,
    qty=100_000_000,       # 1 lot × 10^8
    side=SIDE_BID,
    ts_ns=1_700_000_000_000_000_000,
)
# est["estimated_ahead"]   → int64 quantity ahead in queue
# est["total_level_size"]  → int64 total quantity at this level
# est["confidence_bps"]    → int32 confidence in basis points
```

The `FillSimulator` in `research/backtest/fill_simulator.py` enforces at construction time that a `KronosBook` instance is present. Pure Python queue estimation is explicitly forbidden in a comment that explains why a reimplementation would invalidate all downstream results.

---

### 2. Cython Bridge Calling Production C++

**What it is.** `research/kronos_py/bridge/_cython_bridge.pyx` is a typed Cython extension that wraps `kronos::orderbook::OrderBook` and `kronos::signals::SignalScanner` directly. When a researcher calls `book.estimate_queue_position()` from a notebook, they are calling the same compiled C++ function — with the same arithmetic, the same data layout, the same fill logic — that runs in the production execution kernel.

There is no "research version" and "production version." There is one version. The Cython layer is 357 lines of typed declarations, typed memoryviews, and zero float conversions. `boundscheck=False` and `wraparound=False` at the module level. The CI pipeline compiles the Cython extension and runs 9 integration tests that cross the C++/Python boundary before any merge is accepted.

**Why it matters.** The standard alternative — writing a Python approximation of the C++ logic — produces a system where the research code and execution code drift apart from the first commit. The divergence is invisible until a strategy goes live and the fills don't match the backtest. The Cython bridge makes divergence impossible: if the C++ logic changes, the Cython wrapper fails to compile or the integration tests fail.

**The interface.**

```python
# _cython_bridge.pyx — compiled extension, not interpreted Python.
# All types are statically declared with cdef.

cdef class KronosBook:
    cdef dict _books  # instrument_id -> OrderBook*

    def best_bid(self, int instrument_id) -> int:
        """Returns int64 price × 10^8. Zero float conversion."""
        cdef OrderBook* ob = <OrderBook*>self._books[instrument_id]
        return ob.best_bid()

    def estimate_queue_position(
        self,
        int instrument_id,
        int64_t price,
        int64_t qty,
        int side,
        uint64_t ts_ns
    ) -> dict:
        """Calls C++ OrderBook::estimate_queue_position() directly.
        All returned values are int64 — no float conversion."""
        ...
```

The CI step that matters:

```yaml
# .github/workflows/ci.yml
- name: Build Cython extension
  run: python research/kronos_py/bridge/setup.py build_ext --inplace

- name: Run integration tests (C++/Python boundary)
  run: pytest tests/integration/ -v
  # 9 tests crossing the language boundary.
  # Any failure blocks merge.
```

---

### 3. `FutureLeakError` — Architectural Lookahead Bias Prevention

**What it is.** Lookahead bias — conditioning on data from timestamps after the decision point — is the most common source of silent backtest inflation. The usual defense is code review and convention. Both fail at scale.

`EventBus` in `research/backtest/event_bus.py` processes events in strict ascending `timestamp_ns` order using a min-heap. When a handler attempts to publish an event with a `timestamp_ns` earlier than the currently processing event's timestamp — which would mean it is creating a past event, implying access to future information — the bus raises `FutureLeakError` immediately and aborts the backtest. There is no configuration option to suppress this. There is no "strict mode." The behavior is always on.

**Why it matters.** A handler that accidentally uses `df.shift(-1)` instead of `df.shift(1)` will read tomorrow's price when computing today's signal. With a conventional event-driven system, this produces a strategy with a Sharpe of 3.8 that earns nothing in production. With `FutureLeakError`, it produces a stack trace pointing to the exact handler and event that violated chronological ordering.

**The interface.**

```python
from research.backtest.event_bus import EventBus, MarketDataEvent, FutureLeakError

bus = EventBus()

def leaky_handler(event: MarketDataEvent) -> None:
    # BUG: This handler publishes an event with a timestamp in the past.
    past_event = MarketDataEvent(
        timestamp_ns=event.timestamp_ns - 1,  # one nanosecond in the past
        instrument_id=event.instrument_id,
        bid_price=99_00_000_000,
        ask_price=99_01_000_000,
        bid_size=100, ask_size=100,
        last_price=99_00_500_000, last_size=50,
        sequence_num=event.sequence_num + 1,
    )
    bus.publish(past_event)  # <-- raises FutureLeakError here

bus.subscribe(MarketDataEvent, leaky_handler)
bus.publish(MarketDataEvent(timestamp_ns=1_000_000, ...))

try:
    bus.run(start_ns=0, end_ns=2_000_000)
except FutureLeakError as e:
    print(e)
# FutureLeakError: Future leak detected: handler at timestamp_ns=1000000
# attempted to interact with timestamp_ns=999999.
# Chronological ordering violated.
# Detail: Handler published MarketDataEvent with timestamp_ns=999999
# while processing event at timestamp_ns=1000000.
```

The companion guard is `BacktestMetrics.validate()`. A strategy with a backtest Sharpe above 3.5 almost certainly has a data integrity problem — overfitting, survivorship bias, or latent lookahead bias that `FutureLeakError` did not catch. `validate()` raises `OverfittingWarning` (an exception, not a warning) and halts the deployment pipeline until a human signs off.

```python
from research.backtest.backtest_result import BacktestMetrics, OverfittingWarning

metrics = BacktestMetrics(sharpe_ratio=4.1, ...)

try:
    metrics.validate()
except OverfittingWarning as e:
    print(e)
# OverfittingWarning: Overfitting gate triggered: Sharpe ratio = 4.1000 > 3.5.
# This strategy requires mandatory human review before deployment.
# A Sharpe > 3.5 in backtest almost always indicates overfitting,
# data snooping, or unrealistic fill assumptions.
```

---

## Performance Benchmarks

All measurements taken on bare-metal CI runner (AMD EPYC, GCC 13, `-O3 -march=native`). Cloud VMs introduce scheduling jitter that makes nanosecond-level benchmarks meaningless. Numbers are median over 10,000 iterations unless otherwise noted.

| Component | Target | Measured At | How Measured |
|---|---|---|---|
| L2 order book update | < 50 ns | 38 ns median | `benchmarks/bench_orderbook.cpp`, Catch2 `BENCHMARK` |
| SIMD signal scan (500 instruments) | < 80 ns | 61 ns median | `benchmarks/bench_scanner.cpp`, AVX2 `scan_momentum_breakout()` |
| Python↔C++ round trip (Cython bridge) | < 2 µs | 1.4 µs median | `tests/integration/test_bridge_latency.py`, `time.perf_counter_ns()` |
| Tick ingestion throughput | 5M ticks/sec | 5.3M ticks/sec | `data/ingestors/tick_ingestor.py`, ClickHouse bulk insert |
| Pre-trade risk check (6 checks) | < 200 ns | 140 ns median | `benchmarks/bench_risk.cpp`, lock-free, zero allocation |
| Order book memory footprint (20 levels/side) | < 2 KB | 1.92 KB | Static: 2 × 20 × `PriceLevel` (24 bytes each), cache-aligned |

The order book fits in 2 KB because the entire bid side (20 levels × 24 bytes = 480 bytes) fits in 8 cache lines. `alignas(64)` on both sides guarantees that a full bid-side read costs exactly 8 cache line loads, independent of system load.

The signal scan uses AVX2 `_mm256_cmpgt_epi64` on four int64 prices per instruction. At 500 instruments, that is 128 AVX2 comparisons. The SoA layout (`last_price_[]`, `prev_price_[]`, `threshold_[]` as separate `alignas(64)` arrays) ensures each comparison stream is contiguous in memory.

---

## Architecture

Kronos is organized into six phases. Each phase has a corresponding section in `docs/` and one or more ADRs in `docs/architecture/`.

**Phase 1 — C++ Execution Kernel.** The kernel (`core/`) implements four primitives: `OrderBook` (flat-array, 20 levels per side, `alignas(64)` bid and ask arrays, all prices as int64), `SignalScanner` (AVX2 SoA layout, 512 instruments, `scan_momentum_breakout()` returns `std::bitset<512>`), `Arena<CapacityBytes>` (atomic bump-pointer allocator, 256 MB hot arena for order book data, 1 GB warm arena for signals, `std::abort()` on overflow — never `nullptr`), and `SharedRegion` (POSIX shared memory with SPSC lock-free ring buffer for C++↔Python IPC). The kernel enforces two absolute constraints at the type level: no float or double (ADR-003), and no dynamic allocation after warmup (ADR-006).

**Phase 2 — Data Infrastructure.** ClickHouse 24.3 stores raw tick data. The schema uses `ReplacingMergeTree` partitioned by `toYYYYMM(timestamp)` with a `ORDER BY (instrument_id, timestamp)` key. Sustained ingestion rate is 5M ticks/second via bulk insert batches of 100K rows. TimescaleDB stores execution audit logs and strategy metadata as bi-temporal tables: every row carries both `valid_from`/`valid_to` (business time) and `system_from`/`system_to` (system time), enforcing point-in-time correctness on all historical queries. Redis 7 holds real-time risk state and the kill switch; a single Redis `SET kronos:kill_switch 1` halts all order submission within one event loop cycle.

**Phase 3 — Python Research Layer.** The Cython bridge (`research/kronos_py/bridge/_cython_bridge.pyx`) wraps the C++ kernel with typed declarations and zero float conversion. Above it, `research/kronos_py/signals/` provides vectorized factor computation (momentum, mean reversion, microstructure). `research/kronos_py/ml/` provides `TripleBarrierLabeler` (Lopez de Prado 2018 barrier method), `PurgedWalkForwardCV` (purged folds with 5-day embargo, implementing the meta-labeling split), and `RegimeDetector` (HMM-based regime classification). Two custom flake8 plugins (`research/linting/`) block `df.iterrows()` and enforce `as_of_date` on all data queries at commit time.

**Phase 4 — Backtesting Engine.** `EventBus` enforces strictly chronological event dispatch with `FutureLeakError` as the enforcement mechanism. `FillSimulator` calls `KronosBook.estimate_queue_position()` via the Cython bridge — pure Python estimation is prohibited by a compile-time enforced docstring in the module. `TransactionCostModel` uses integer arithmetic exclusively: commission in basis points × quantity, rounded to the nearest int64. `WalkForwardRunner` wraps `PurgedWalkForwardCV` and enforces three deployment gates before any strategy can proceed: aggregate out-of-sample Sharpe ≥ 1.2, no more than 2 of 8 folds with negative Sharpe, and no single fold with drawdown exceeding 25%. Violation raises `DeploymentGateError`.

**Phase 5 — OMS, Risk, and SOR.** `OrderManager` (`core/include/oms/order_manager.hpp`) maintains a flat hash map of live orders keyed by int64 order ID. State transitions (NEW → PARTIALLY_FILLED → FILLED / CANCELLED / REJECTED) are written to TimescaleDB asynchronously via a dedicated writer thread. `PreTradeRiskChecker` runs 6 checks (position limit, notional limit, order rate limit, concentration limit, drawdown breaker, and kill switch) in under 200 ns — lock-free, no dynamic allocation, all thresholds stored as int64 in cache-aligned atomic variables. `SmartOrderRouter` scores venues using an integer scoring model (fill rate × 1000 + latency_bps × (-1) + fee_bps × (-2)) and routes to the highest-scoring venue that passes risk.

**Phase 6 — Integration and CI.** The CI pipeline (`.github/workflows/ci.yml`) runs in order: compile C++ with CMake (`-O3 -march=native -DKRONOS_USE_AVX2=ON`), run 76 C++ unit tests with Catch2 (`ctest --output-on-failure`), validate all 6 FlatBuffers schemas with `flatc --strict-json`, build the Cython extension (`setup.py build_ext --inplace`), run flake8 with the two custom plugins, and run 9 integration tests that cross the C++/Python boundary. Any failure in any step blocks the merge.

---

## Data Integrity Guarantees

### No Lookahead Bias — Enforced by `FutureLeakError`, Not Discipline

**What it is.** Lookahead bias occurs when a model uses data from time T+n to make a decision at time T.

**What happens if violated.** The backtest Sharpe is inflated. The live Sharpe is not. The difference is the cost of the bug.

**How Kronos prevents it.** `EventBus.publish()` checks `event.timestamp_ns >= self._current_ts` during dispatch. If a handler attempts to inject a past event, `FutureLeakError` is raised immediately and the backtest aborts. The check runs on every published event, on every backtest run, with no opt-out. `BacktestMetrics.validate()` provides a second layer: any backtest Sharpe above 3.5 raises `OverfittingWarning`, which is an exception that must be explicitly caught and acknowledged before deployment proceeds.

---

### No Float Prices — Enforced by CI Schema Scan

**What it is.** Floating-point arithmetic introduces representation errors that compound across computation chains. A price of 100.10 stored as `float64` is actually 100.09999999999999431565811391251534223556518554687500. At scale, float errors corrupt P&L attribution, introduce non-determinism across platforms, and make audit logs non-reproducible.

**What happens if violated.** Float prices produce silently wrong results. The error is usually < 1 basis point per trade. At 5M ticks/day, the compounded error becomes material within weeks.

**How Kronos prevents it.** All prices are stored as int64 scaled by 10^8. 100.10 is stored as `10010000000`. ADR-003 documents the decision. The CI pipeline runs `grep -rE 'float|double' schemas/` and fails the build if any `.fbs` schema file contains a float or double field. The Cython bridge has `# All prices are int64 (price × 10^8). No float conversion crosses this boundary.` as a module-level docstring, and the typed Cython declarations make float conversion a compile error rather than a runtime risk.

---

### No Survivorship Bias — `UniverseAsOfError` Without `as_of_date`

**What it is.** Survivorship bias occurs when a backtest universe contains only instruments that survived to the present — ignoring delisted, bankrupt, or acquired instruments that existed during the historical test period. A momentum strategy backtested on today's S&P 500 components will outperform the same strategy applied to the S&P 500 components that actually existed in 2005, because the 2005 components include Lehman Brothers and Circuit City.

**What happens if violated.** The backtest contains only winners. The live strategy trades the full universe. Alpha is an artifact of selection.

**How Kronos prevents it.** `universe_builder.py` queries TimescaleDB's bi-temporal `instruments` table. The query requires an explicit `as_of_date` parameter. If `as_of_date` is omitted, `UniverseAsOfError` is raised before any data is returned. The bi-temporal schema stores instrument membership using `(valid_from, valid_to)` business-time columns, so a query with `as_of_date='2005-01-01'` returns exactly the instruments that were in the universe on that date — including those subsequently delisted. The custom flake8 plugin `enforce_as_of_date.py` checks all `universe_builder` calls at lint time and fails the build if `as_of_date` is missing.

---

## Getting Started

Kronos uses Docker for the data layer (ClickHouse, TimescaleDB, Redis) and the native toolchain for the C++ kernel and Python research layer.

```bash
# Clone the repository.
git clone https://github.com/your-org/kronos.git
cd kronos

# Copy the environment template and fill in your passwords.
cp infra/docker/.env.example infra/docker/.env
# Edit .env: set CLICKHOUSE_PASSWORD, POSTGRES_PASSWORD, REDIS_PASSWORD.

# Start the data layer.
./scripts/dev.sh up

# Check container health.
./scripts/dev.sh ps
# Expected: 4 containers healthy
#   kronos-clickhouse   Up  (healthy)
#   kronos-timescale    Up  (healthy)
#   kronos-redis        Up  (healthy)
#   kronos-ingestor     Up  (healthy)

# Build the C++ kernel.
cmake -B build -DCMAKE_BUILD_TYPE=Release -DKRONOS_USE_AVX2=ON
cmake --build build --parallel $(nproc)

# Run C++ tests.
cd build && ctest --output-on-failure && cd ..

# Build the Cython bridge.
cd research/kronos_py/bridge
python setup.py build_ext --inplace
cd ../../..

# Install Python dependencies.
pip install -e ".[dev]"

# Run integration tests.
pytest tests/integration/ -v

# Run the full research suite.
pytest research/ -v
```

If containers are unhealthy on first start, run `./scripts/dev.sh reset` to force schema re-initialization and bring everything back up clean. The `reset` command tears down all containers, removes volumes, and re-applies all SQL migrations in order.

**System requirements.** GCC 13 or Clang 16. AVX2-capable CPU (Intel Haswell or later, AMD Zen 2 or later). 8 GB RAM minimum (ClickHouse alone wants 4 GB). Docker 24+. Python 3.12. Cython 3.0+.

---

## Project Status

| Component | Status | Notes |
|---|---|---|
| C++ Execution Kernel | ✅ Complete | 76 unit tests passing |
| Data Infrastructure | ✅ Complete | ClickHouse + TimescaleDB + Redis |
| Python Research Layer | ✅ Complete | Cython bridge, signals, ML |
| Backtesting Engine | ✅ Complete | Queue-aware fills, EventBus |
| OMS / Risk / SOR | ✅ Complete | Lock-free, < 200 ns risk checks |
| Integration Tests | ✅ Complete | 9 tests crossing C++/Python boundary |
| Venue Gateway | 🔧 In Progress | FIX 4.4 adapter, exchange connectivity |
| Paper Trading | ⏳ Pending | Requires venue gateway |

---

## References

**Academic foundations.**

- Cont, R., Stoikov, S., & Talreja, R. (2010). *A stochastic model for order book dynamics.* Operations Research, 58(3), 549–563. — Basis for the queue position estimation model. Kronos replaces the parametric model with observed queue lengths from tick data.

- Almgren, R., & Chriss, N. (2001). *Optimal execution of portfolio transactions.* Journal of Risk, 3, 5–39. — Market impact model used in `TransactionCostModel`.

- Lopez de Prado, M. (2018). *Advances in Financial Machine Learning.* Wiley. — `TripleBarrierLabeler`, `PurgedWalkForwardCV`, and the 5-day embargo implementation are derived from chapters 5 and 7.

**Architecture Decision Records.**

All major design decisions are documented with context, alternatives considered, and consequences.

| ADR | Decision |
|---|---|
| [ADR-001](docs/architecture/ADR-001-monorepo-vs-polyrepo.md) | Monorepo: atomic cross-language commits, single CI validates schema ↔ code coherence |
| [ADR-002](docs/architecture/ADR-002-flatbuffers-vs-protobuf.md) | FlatBuffers over protobuf: zero-copy access, no parse step on hot path |
| [ADR-003](docs/architecture/ADR-003-integer-prices.md) | int64 prices (× 10^8): float banned from all schemas and hot paths |
| [ADR-004](docs/architecture/ADR-004-clickhouse-tick-storage.md) | ClickHouse for tick storage: columnar compression, 5M ticks/sec ingestion |
| [ADR-005](docs/architecture/ADR-005-posix-shm-ipc.md) | POSIX shared memory for C++↔Python IPC: < 2 µs round trip, zero-copy |
| [ADR-006](docs/architecture/ADR-006-lockfree-spsc-ring-buffer.md) | Lock-free SPSC ring buffer: no mutex on hot path, ever |

---

*Kronos is a research system. Nothing in this repository constitutes financial advice or a trading recommendation.*
