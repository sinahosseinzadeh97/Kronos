// price_level.hpp — Trivially copyable price level for flat-array order book.
//
// Exactly 24 bytes. Standard-layout. No padding surprises.
// Price is int64 × 10^8. No float/double anywhere.

#pragma once

#include <cstdint>
#include <type_traits>

namespace kronos::orderbook {

/// A single price level in the order book.
///
/// Layout (24 bytes, no padding):
///   [0..7]   int64_t  price           — price × 10^8
///   [8..11]  uint32_t size            — total quantity at this level
///   [12..15] uint32_t num_orders      — number of resting orders
///   [16..23] uint64_t last_update_seq — sequence number of last update
struct PriceLevel {
    int64_t  price;            // Price × 10^8
    uint32_t size;             // Total quantity at this level
    uint32_t num_orders;       // Number of resting orders at this level
    uint64_t last_update_seq;  // Sequence number of the last update
};

// Hard size constraint: exactly 24 bytes, no padding.
static_assert(sizeof(PriceLevel) == 24,
              "PriceLevel must be exactly 24 bytes");

// Must be trivially copyable for memcpy/memmove in hot-path array operations.
static_assert(std::is_trivially_copyable_v<PriceLevel>,
              "PriceLevel must be trivially copyable");

// Must be standard-layout for cross-process IPC.
static_assert(std::is_standard_layout_v<PriceLevel>,
              "PriceLevel must be standard-layout for IPC");

}  // namespace kronos::orderbook
