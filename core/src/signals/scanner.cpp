// scanner.cpp — AVX2 SIMD signal scanner implementation.
//
// Compile-time guard: requires AVX2. Processes 4 × int64 per register.
// 512 instruments / 4 = 128 SIMD iterations.

#ifndef __AVX2__
#error "AVX2 is required to build the Kronos signal scanner. Compile with -mavx2 -march=native."
#endif

#include "signals/scanner.hpp"

#include <cstring>
#include <immintrin.h>

namespace kronos::signals {

SignalScanner::SignalScanner() noexcept {
    std::memset(last_price_, 0, sizeof(last_price_));
    std::memset(prev_price_, 0, sizeof(prev_price_));
    std::memset(threshold_, 0, sizeof(threshold_));
}

void SignalScanner::update_price(std::size_t idx, int64_t price) noexcept {
    if (idx < kMaxInstruments) {
        last_price_[idx] = price;
    }
}

void SignalScanner::set_threshold(std::size_t idx, int64_t threshold) noexcept {
    if (idx < kMaxInstruments) {
        threshold_[idx] = threshold;
    }
}

void SignalScanner::snapshot_prices() noexcept {
    std::memcpy(prev_price_, last_price_, sizeof(last_price_));
}

std::bitset<kMaxInstruments> SignalScanner::scan_momentum_breakout() const noexcept {
    std::bitset<kMaxInstruments> result;

    // Process 4 int64 values per __m256i register.
    // 512 instruments / 4 = 128 iterations.
    for (std::size_t i = 0; i < kMaxInstruments; i += 4) {
        // Load 4 last prices, 4 prev prices, 4 thresholds.
        __m256i last = _mm256_load_si256(
            reinterpret_cast<const __m256i*>(&last_price_[i]));
        __m256i prev = _mm256_load_si256(
            reinterpret_cast<const __m256i*>(&prev_price_[i]));
        __m256i thresh = _mm256_load_si256(
            reinterpret_cast<const __m256i*>(&threshold_[i]));

        // delta = last - prev
        __m256i delta = _mm256_sub_epi64(last, prev);

        // abs(delta): negate where negative, keep where positive.
        // For int64: sign = delta >> 63 (arithmetic shift)
        // abs = (delta ^ sign) - sign
        __m256i sign = _mm256_srai_epi32(delta, 31);
        // Broadcast the sign of each 64-bit lane:
        // Shuffle to replicate high 32-bit sign across both halves.
        sign = _mm256_shuffle_epi32(sign, 0xF5);  // 0b11110101 = replicate odd

        __m256i abs_delta = _mm256_sub_epi64(
            _mm256_xor_si256(delta, sign), sign);

        // Compare: abs(delta) > threshold
        // AVX2 has _mm256_cmpgt_epi64 (requires signed comparison).
        // We want abs_delta > thresh, i.e., NOT (abs_delta <= thresh).
        __m256i gt = _mm256_cmpgt_epi64(abs_delta, thresh);

        // Extract the comparison mask. _mm256_movemask_epi8 gives 32 bits.
        // We need 4 bits (one per int64 lane).
        int mask = _mm256_movemask_epi8(gt);

        // Each int64 lane occupies 8 bytes → bits [0..7], [8..15], [16..23], [24..31].
        // A lane is "set" if all 8 bits are 1 (0xFF byte pattern).
        if (mask & 0x000000FF) result.set(i + 0);
        if (mask & 0x0000FF00) result.set(i + 1);
        if (mask & 0x00FF0000) result.set(i + 2);
        if (mask & 0xFF000000) result.set(i + 3);
    }

    return result;
}

}  // namespace kronos::signals
