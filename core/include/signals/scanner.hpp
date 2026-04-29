// scanner.hpp — SoA layout signal scanner with AVX2 SIMD momentum breakout.
//
// 512 instruments. 4 × int64 per __m256i register.
// scan_momentum_breakout() → std::bitset<512>.

#pragma once

#include <bitset>
#include <cstddef>
#include <cstdint>

namespace kronos::signals {

inline constexpr std::size_t kMaxInstruments = 512;

/// SoA signal scanner. AVX2 SIMD scan for momentum breakouts.
/// All prices are int64 × 10^8. No float/double.
class SignalScanner {
 public:
    SignalScanner() noexcept;

    void update_price(std::size_t idx, int64_t price) noexcept;
    void set_threshold(std::size_t idx, int64_t threshold) noexcept;
    void snapshot_prices() noexcept;

    [[nodiscard]] std::bitset<kMaxInstruments> scan_momentum_breakout() const noexcept;

    [[nodiscard]] const int64_t* last_prices() const noexcept { return last_price_; }
    [[nodiscard]] const int64_t* prev_prices() const noexcept { return prev_price_; }
    [[nodiscard]] const int64_t* thresholds() const noexcept { return threshold_; }

 private:
    alignas(64) int64_t last_price_[kMaxInstruments];
    alignas(64) int64_t prev_price_[kMaxInstruments];
    alignas(64) int64_t threshold_[kMaxInstruments];
};

}  // namespace kronos::signals
