// book.hpp — Flat-array order book with cache-aligned bid/ask arrays.
//
// Max 20 levels per side. alignas(64) arrays.
// No dynamic allocation. No float/double. int64 prices only.
// All operations are O(n) where n ≤ 20 — effectively constant time.

#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <type_traits>

#include "orderbook/price_level.hpp"

namespace kronos::orderbook {

/// Maximum number of price levels per side.
inline constexpr std::size_t kMaxLevels = 20;

/// Side of the book.
enum class Side : uint8_t {
    Bid = 0,
    Ask = 1,
};

/// Queue position estimate for a resting limit order.
/// Mirrors fills.fbs QueuePositionEstimate schema exactly.
struct QueuePositionEstimate {
    uint64_t order_id;          // Internal order ID
    int64_t  price;             // Resting price level (price × 10^8)
    int64_t  estimated_ahead;   // Estimated quantity ahead in queue (qty × 10^8)
    int64_t  total_level_size;  // Total quantity at this price level (qty × 10^8)
    uint64_t timestamp_ns;      // Estimation timestamp, nanos since epoch
    int32_t  confidence_bps;    // Confidence in basis points (0–10000)
    int32_t  _padding;          // Alignment padding
    Side     side;              // Order side
    uint8_t  _pad2[7];         // Pad to 8-byte boundary
};

static_assert(std::is_standard_layout_v<QueuePositionEstimate>,
              "QueuePositionEstimate must be standard-layout");
static_assert(std::is_trivially_copyable_v<QueuePositionEstimate>,
              "QueuePositionEstimate must be trivially copyable");

/// Flat-array order book.
///
/// Bids are sorted descending (best bid at index 0).
/// Asks are sorted ascending (best ask at index 0).
/// Each side is cache-line aligned for minimal cache thrashing.
class OrderBook {
 public:
    OrderBook() noexcept;

    /// Apply a price level update.
    /// If size == 0, the level is removed.
    /// If the price already exists, the level is updated in-place.
    /// If the price is new, it is inserted in sorted order.
    /// Returns true if the update modified the book.
    bool apply_update(Side side, int64_t price, uint32_t size,
                      uint32_t num_orders, uint64_t seq) noexcept;

    /// Best bid price. Returns 0 if no bids.
    [[nodiscard]] int64_t best_bid() const noexcept;

    /// Best ask price. Returns 0 if no asks.
    [[nodiscard]] int64_t best_ask() const noexcept;

    /// Mid price = (best_bid + best_ask) / 2.
    /// Returns 0 if either side is empty.
    [[nodiscard]] int64_t mid_price() const noexcept;

    /// Spread in basis points: (ask - bid) * 10000 / mid.
    /// Returns 0 if either side is empty or mid is 0.
    [[nodiscard]] int64_t spread_bps() const noexcept;

    /// Estimate queue position for a resting limit order.
    [[nodiscard]] QueuePositionEstimate estimate_queue_position(
        uint64_t order_id, Side side, int64_t price,
        int64_t qty_ahead, uint64_t timestamp_ns) const noexcept;

    /// Access bid levels (sorted descending by price).
    [[nodiscard]] const PriceLevel* bids() const noexcept { return bids_; }

    /// Access ask levels (sorted ascending by price).
    [[nodiscard]] const PriceLevel* asks() const noexcept { return asks_; }

    /// Number of active bid levels.
    [[nodiscard]] std::size_t bid_count() const noexcept { return bid_count_; }

    /// Number of active ask levels.
    [[nodiscard]] std::size_t ask_count() const noexcept { return ask_count_; }

    /// Reset the book to empty.
    void clear() noexcept;

 private:
    /// Apply update to one side. Returns true if modified.
    bool apply_side(PriceLevel* levels, std::size_t& count,
                    int64_t price, uint32_t size, uint32_t num_orders,
                    uint64_t seq, bool descending) noexcept;

    // Each side is cache-line aligned.
    // 20 levels × 24 bytes = 480 bytes per side.
    alignas(64) PriceLevel bids_[kMaxLevels];
    alignas(64) PriceLevel asks_[kMaxLevels];

    std::size_t bid_count_;
    std::size_t ask_count_;
};

}  // namespace kronos::orderbook
