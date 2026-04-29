// bench_scanner.cpp — Measures scan_momentum_breakout() latency using rdtsc.
// 10M iterations, outputs P50/P95/P99/P99.9.

#include "signals/scanner.hpp"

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

int main() {
    kronos::signals::SignalScanner scanner;

    // Setup: populate 500 instruments with prices and thresholds.
    for (std::size_t i = 0; i < 500; ++i) {
        int64_t base_price = (1000 + static_cast<int64_t>(i)) * 100000000LL;
        scanner.update_price(i, base_price);
        scanner.set_threshold(i, 50000000LL);  // 0.5 in fixed-point
    }

    // Snapshot, then update some prices to create breakouts.
    scanner.snapshot_prices();
    for (std::size_t i = 0; i < 500; i += 10) {
        int64_t base_price = (1000 + static_cast<int64_t>(i)) * 100000000LL;
        scanner.update_price(i, base_price + 100000000LL);  // +1.0 breakout
    }

    std::vector<uint64_t> latencies;
    latencies.reserve(kIterations);

    volatile std::size_t sink = 0;

    for (int i = 0; i < kIterations; ++i) {
        uint64_t t0 = rdtsc_start();
        auto result = scanner.scan_momentum_breakout();
        uint64_t t1 = rdtsc_end();

        sink = result.count();  // Prevent optimization.
        latencies.push_back(t1 - t0);
    }

    print_percentiles("scan_momentum_breakout (500 instruments)", latencies);
    std::printf("  Breakout count: %zu\n", static_cast<std::size_t>(sink));

    return 0;
}
