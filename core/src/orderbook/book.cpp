// book.cpp — Flat-array order book implementation.

#include "orderbook/book.hpp"

#include <algorithm>
#include <cstring>

namespace kronos::orderbook {

OrderBook::OrderBook() noexcept : bid_count_{0}, ask_count_{0} {
    std::memset(bids_, 0, sizeof(bids_));
    std::memset(asks_, 0, sizeof(asks_));
}

void OrderBook::clear() noexcept {
    bid_count_ = 0;
    ask_count_ = 0;
    std::memset(bids_, 0, sizeof(bids_));
    std::memset(asks_, 0, sizeof(asks_));
}

bool OrderBook::apply_update(Side side, int64_t price, uint32_t size,
                             uint32_t num_orders, uint64_t seq) noexcept {
    if (side == Side::Bid) {
        return apply_side(bids_, bid_count_, price, size, num_orders, seq,
                          /*descending=*/true);
    } else {
        return apply_side(asks_, ask_count_, price, size, num_orders, seq,
                          /*descending=*/false);
    }
}

bool OrderBook::apply_side(PriceLevel* levels, std::size_t& count,
                           int64_t price, uint32_t size, uint32_t num_orders,
                           uint64_t seq, bool descending) noexcept {
    // Search for existing level.
    for (std::size_t i = 0; i < count; ++i) {
        if (levels[i].price == price) {
            if (size == 0) {
                // Remove level: shift remaining levels down.
                std::memmove(&levels[i], &levels[i + 1],
                             (count - i - 1) * sizeof(PriceLevel));
                --count;
                // Zero the vacated slot.
                std::memset(&levels[count], 0, sizeof(PriceLevel));
                return true;
            }
            // Update existing level.
            levels[i].size = size;
            levels[i].num_orders = num_orders;
            levels[i].last_update_seq = seq;
            return true;
        }
    }

    // Price not found. If size == 0, nothing to remove.
    if (size == 0) {
        return false;
    }

    // Insert new level if capacity allows.
    if (count >= kMaxLevels) {
        // Book is full. Check if new price should replace worst level.
        // For bids (descending): replace if price > worst bid.
        // For asks (ascending): replace if price < worst ask.
        const int64_t worst_price = levels[count - 1].price;
        bool should_replace = descending ? (price > worst_price)
                                         : (price < worst_price);
        if (!should_replace) {
            return false;
        }
        // Replace the worst level, then re-insert in sorted position below.
        --count;
    }

    // Find insertion point to maintain sorted order.
    std::size_t insert_pos = 0;
    if (descending) {
        // Bids: sorted descending (best/highest first).
        while (insert_pos < count && levels[insert_pos].price > price) {
            ++insert_pos;
        }
    } else {
        // Asks: sorted ascending (best/lowest first).
        while (insert_pos < count && levels[insert_pos].price < price) {
            ++insert_pos;
        }
    }

    // Shift levels to make room.
    if (insert_pos < count) {
        std::memmove(&levels[insert_pos + 1], &levels[insert_pos],
                     (count - insert_pos) * sizeof(PriceLevel));
    }

    // Insert the new level.
    levels[insert_pos].price = price;
    levels[insert_pos].size = size;
    levels[insert_pos].num_orders = num_orders;
    levels[insert_pos].last_update_seq = seq;
    ++count;

    return true;
}

int64_t OrderBook::best_bid() const noexcept {
    return bid_count_ > 0 ? bids_[0].price : 0;
}

int64_t OrderBook::best_ask() const noexcept {
    return ask_count_ > 0 ? asks_[0].price : 0;
}

int64_t OrderBook::mid_price() const noexcept {
    if (bid_count_ == 0 || ask_count_ == 0) {
        return 0;
    }
    return (bids_[0].price + asks_[0].price) / 2;
}

int64_t OrderBook::spread_bps() const noexcept {
    if (bid_count_ == 0 || ask_count_ == 0) {
        return 0;
    }
    const int64_t mid = mid_price();
    if (mid == 0) {
        return 0;
    }
    // spread_bps = (ask - bid) * 10000 / mid
    return (asks_[0].price - bids_[0].price) * 10000 / mid;
}

QueuePositionEstimate OrderBook::estimate_queue_position(
    uint64_t order_id, Side side, int64_t price,
    int64_t qty_ahead, uint64_t timestamp_ns) const noexcept {

    QueuePositionEstimate est{};
    est.order_id = order_id;
    est.price = price;
    est.side = side;
    est.timestamp_ns = timestamp_ns;
    est._padding = 0;
    std::memset(est._pad2, 0, sizeof(est._pad2));

    // Find the price level.
    const PriceLevel* levels = (side == Side::Bid) ? bids_ : asks_;
    const std::size_t count = (side == Side::Bid) ? bid_count_ : ask_count_;

    for (std::size_t i = 0; i < count; ++i) {
        if (levels[i].price == price) {
            est.total_level_size = static_cast<int64_t>(levels[i].size);
            // Clamp qty_ahead to total level size.
            est.estimated_ahead = (qty_ahead <= est.total_level_size)
                                      ? qty_ahead
                                      : est.total_level_size;
            // Confidence: higher when level has more orders (better estimate).
            // Simple heuristic: 8000 bps base, +200 per order up to 10000.
            int32_t conf = 8000;
            if (levels[i].num_orders > 10) {
                conf = 10000;
            } else {
                conf = 8000 + static_cast<int32_t>(levels[i].num_orders) * 200;
            }
            est.confidence_bps = conf;
            return est;
        }
    }

    // Price level not found.
    est.total_level_size = 0;
    est.estimated_ahead = 0;
    est.confidence_bps = 0;
    return est;
}

}  // namespace kronos::orderbook
