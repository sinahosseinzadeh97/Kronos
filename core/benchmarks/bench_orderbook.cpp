// bench_orderbook.cpp — Measures apply_update() latency using rdtsc.
// 10M iterations, outputs P50/P95/P99/P99.9.

#include "orderbook/book.hpp"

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
    kronos::orderbook::OrderBook book;
    std::vector<uint64_t> latencies;
    latencies.reserve(kIterations);

    // Pre-populate with some levels.
    for (int i = 0; i < 10; ++i) {
        int64_t bid_price = (10000 - i) * 100000000LL;
        int64_t ask_price = (10001 + i) * 100000000LL;
        book.apply_update(kronos::orderbook::Side::Bid, bid_price,
                          100 + i, 5, static_cast<uint64_t>(i));
        book.apply_update(kronos::orderbook::Side::Ask, ask_price,
                          100 + i, 5, static_cast<uint64_t>(i));
    }

    // Benchmark: update existing level (most common hot-path operation).
    int64_t price = 10000LL * 100000000LL;  // Best bid.
    for (int i = 0; i < kIterations; ++i) {
        uint32_t size = static_cast<uint32_t>(100 + (i & 0xFF));
        uint64_t seq = static_cast<uint64_t>(i + 20);

        uint64_t t0 = rdtsc_start();
        book.apply_update(kronos::orderbook::Side::Bid, price, size, 5, seq);
        uint64_t t1 = rdtsc_end();

        latencies.push_back(t1 - t0);
    }

    print_percentiles("apply_update (existing level)", latencies);

    // Benchmark: insert new level.
    latencies.clear();
    for (int i = 0; i < kIterations; ++i) {
        book.clear();
        // Insert a fresh level each time.
        int64_t new_price = (5000 + (i % 100)) * 100000000LL;

        uint64_t t0 = rdtsc_start();
        book.apply_update(kronos::orderbook::Side::Bid, new_price,
                          50, 3, static_cast<uint64_t>(i));
        uint64_t t1 = rdtsc_end();

        latencies.push_back(t1 - t0);
    }

    print_percentiles("apply_update (new level, empty book)", latencies);

    return 0;
}
