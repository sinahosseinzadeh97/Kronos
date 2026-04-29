// bench_arena.cpp — Measures arena allocation throughput using rdtsc.
// 10M iterations, outputs P50/P95/P99/P99.9.

#include "memory/arena.hpp"

#include <algorithm>
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <vector>

#ifdef __x86_64__
#include <x86intrin.h>
static inline uint64_t rdtsc_start() {
    unsigned int aux;
    return __rdtscp(&aux);
}
static inline uint64_t rdtsc_end() {
    unsigned int aux;
    return __rdtscp(&aux);
}
#elif defined(__aarch64__)
static inline uint64_t rdtsc_start() {
    uint64_t val;
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(val));
    return val;
}
static inline uint64_t rdtsc_end() {
    uint64_t val;
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(val));
    return val;
}
#endif

static constexpr int kIterations = 10'000'000;

// Use a smaller arena for benchmarking to avoid allocating 256MB.
static constexpr std::size_t kBenchArenaSize = 512 * 1024 * 1024;  // 512 MB

static void print_percentiles(const char* name, std::vector<uint64_t>& data) {
    std::sort(data.begin(), data.end());
    auto pct = [&](double p) -> uint64_t {
        std::size_t idx = static_cast<std::size_t>(p * data.size());
        if (idx >= data.size()) idx = data.size() - 1;
        return data[idx];
    };
    std::printf("[%s]  P50=%" PRIu64 "  P95=%" PRIu64 "  P99=%" PRIu64 "  P99.9=%" PRIu64 "  (cycles)\n",
                name, pct(0.50), pct(0.95), pct(0.99), pct(0.999));
}

struct alignas(64) CacheLine {
    uint8_t data[64];
};

int main() {
    // Allocate arena on heap (too large for stack).
    auto* arena = new kronos::memory::Arena<kBenchArenaSize>();

    std::vector<uint64_t> latencies;
    latencies.reserve(kIterations);

    // Benchmark: allocate 64-byte blocks (cache-line sized).
    for (int i = 0; i < kIterations; ++i) {
        // Reset arena every 1M allocations to avoid overflow.
        if ((i % 1'000'000) == 0) {
            arena->reset();
        }

        uint64_t t0 = rdtsc_start();
        volatile auto* p = arena->allocate<CacheLine>();
        uint64_t t1 = rdtsc_end();

        (void)p;  // Prevent optimization.
        latencies.push_back(t1 - t0);
    }

    print_percentiles("arena.allocate<64B>", latencies);

    // Benchmark: reset latency.
    latencies.clear();
    for (int i = 0; i < kIterations; ++i) {
        uint64_t t0 = rdtsc_start();
        arena->reset();
        uint64_t t1 = rdtsc_end();
        latencies.push_back(t1 - t0);
    }

    print_percentiles("arena.reset()", latencies);

    delete arena;
    return 0;
}
