# distutils: language = c++
# cython: language_level=3, boundscheck=False, wraparound=False
"""
_cython_bridge.pyx — Cython wrapper exposing the C++ order book kernel to Python.

All prices are int64 (price × 10^8). No float conversion crosses this boundary.
Typed memoryviews provide bulk price array access for vectorized research.
"""

from libc.stdint cimport int64_t, uint64_t, uint32_t, uint8_t, int32_t
from libcpp cimport bool as cbool
from cpython.mem cimport PyMem_Malloc, PyMem_Free

import numpy as np
cimport numpy as np

np.import_array()


# ---------------------------------------------------------------------------
# C++ declarations matching core/include/orderbook/
# ---------------------------------------------------------------------------
cdef extern from "orderbook/price_level.hpp" namespace "kronos::orderbook":
    cdef struct PriceLevel:
        int64_t  price
        uint32_t size
        uint32_t num_orders
        uint64_t last_update_seq


cdef extern from "orderbook/book.hpp" namespace "kronos::orderbook":
    cdef enum class Side(uint8_t):
        Bid = 0
        Ask = 1

    cdef struct QueuePositionEstimate:
        uint64_t order_id
        int64_t  price
        int64_t  estimated_ahead
        int64_t  total_level_size
        uint64_t timestamp_ns
        int32_t  confidence_bps
        int32_t  _padding
        Side     side
        uint8_t  _pad2[7]

    cdef cppclass OrderBook:
        OrderBook() noexcept
        cbool apply_update(Side side, int64_t price, uint32_t size,
                           uint32_t num_orders, uint64_t seq) noexcept
        int64_t best_bid() noexcept
        int64_t best_ask() noexcept
        int64_t mid_price() noexcept
        int64_t spread_bps() noexcept
        QueuePositionEstimate estimate_queue_position(
            uint64_t order_id, Side side, int64_t price,
            int64_t qty_ahead, uint64_t timestamp_ns) noexcept
        const PriceLevel* bids() noexcept
        const PriceLevel* asks() noexcept
        size_t bid_count() noexcept
        size_t ask_count() noexcept
        void clear() noexcept


# ---------------------------------------------------------------------------
# Side constants for Python callers
# ---------------------------------------------------------------------------
SIDE_BID = 0
SIDE_ASK = 1


# ---------------------------------------------------------------------------
# KronosBook — Multi-instrument book manager
# ---------------------------------------------------------------------------
cdef class KronosBook:
    """Manages order books for multiple instruments via the C++ kernel.

    All prices are int64 (price × 10^8).  No float/double conversion.

    Usage::

        book = KronosBook()
        book.apply_update(instrument_id=1, side=SIDE_BID,
                          price=100_00000000, size=10, num_orders=3, seq=1)
        bid = book.best_bid(1)   # int64
    """

    cdef dict _books  # instrument_id -> OrderBook*

    def __cinit__(self):
        self._books = {}

    def __dealloc__(self):
        cdef OrderBook* ob
        for iid in list(self._books.keys()):
            ob = <OrderBook*>self._books[iid]
            del ob
        self._books.clear()

    cdef OrderBook* _get_or_create(self, int instrument_id):
        """Return the OrderBook* for an instrument, creating if needed."""
        cdef OrderBook* ob
        if instrument_id not in self._books:
            ob = new OrderBook()
            self._books[instrument_id] = <size_t>ob
            return ob
        return <OrderBook*>self._books[instrument_id]

    # -- Mutations -----------------------------------------------------------

    def apply_update(self, int instrument_id, int side,
                     int64_t price, uint32_t size,
                     uint32_t num_orders, uint64_t seq):
        """Apply a price level update to the specified instrument's book.

        Args:
            instrument_id: Instrument identifier.
            side:          0 = Bid, 1 = Ask.
            price:         Price as int64 (price × 10^8).
            size:          Total quantity at this level.
            num_orders:    Number of resting orders.
            seq:           Exchange sequence number.

        Returns:
            True if the update modified the book.
        """
        cdef OrderBook* ob = self._get_or_create(instrument_id)
        cdef Side cpp_side = Side.Bid if side == 0 else Side.Ask
        return ob.apply_update(cpp_side, price, size, num_orders, seq)

    def clear(self, int instrument_id):
        """Reset a specific instrument's book to empty."""
        cdef OrderBook* ob
        if instrument_id in self._books:
            ob = <OrderBook*>self._books[instrument_id]
            ob.clear()

    def clear_all(self):
        """Reset all instruments' books to empty."""
        cdef OrderBook* ob
        for iid in self._books:
            ob = <OrderBook*>self._books[iid]
            ob.clear()

    # -- Queries (int64 only) ------------------------------------------------

    def best_bid(self, int instrument_id) -> int:
        """Best bid price for an instrument. Returns 0 if no bids.

        Returns:
            int64 price (price × 10^8).
        """
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return 0
        ob = <OrderBook*>self._books[instrument_id]
        return ob.best_bid()

    def best_ask(self, int instrument_id) -> int:
        """Best ask price for an instrument. Returns 0 if no asks.

        Returns:
            int64 price (price × 10^8).
        """
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return 0
        ob = <OrderBook*>self._books[instrument_id]
        return ob.best_ask()

    def mid_price(self, int instrument_id) -> int:
        """Mid price = (best_bid + best_ask) / 2. Returns 0 if either side empty.

        Returns:
            int64 price (price × 10^8).
        """
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return 0
        ob = <OrderBook*>self._books[instrument_id]
        return ob.mid_price()

    def spread_bps(self, int instrument_id) -> int:
        """Spread in basis points. Returns 0 if either side empty.

        Returns:
            int64 spread in bps.
        """
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return 0
        ob = <OrderBook*>self._books[instrument_id]
        return ob.spread_bps()

    def estimate_queue_position(self, int instrument_id,
                                int64_t price, int64_t qty,
                                int side, uint64_t ts_ns) -> dict:
        """Estimate queue position for a resting limit order.

        Args:
            instrument_id: Instrument to query.
            price:         Limit price as int64 (price × 10^8).
            qty:           Quantity ahead estimate as int64 (qty × 10^8).
            side:          0 = Bid, 1 = Ask.
            ts_ns:         Estimation timestamp (nanoseconds since epoch).

        Returns:
            dict with keys: order_id, price, estimated_ahead,
            total_level_size, timestamp_ns, confidence_bps, side.
            All numeric values are int64 — no float conversion.
        """
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return {
                "order_id": 0,
                "price": 0,
                "estimated_ahead": 0,
                "total_level_size": 0,
                "timestamp_ns": 0,
                "confidence_bps": 0,
                "side": side,
            }

        ob = <OrderBook*>self._books[instrument_id]
        cdef Side cpp_side = Side.Bid if side == 0 else Side.Ask
        cdef QueuePositionEstimate est = ob.estimate_queue_position(
            0,          # order_id = 0 for estimation
            cpp_side,
            price,
            qty,
            ts_ns,
        )
        return {
            "order_id": <int64_t>est.order_id,
            "price": est.price,
            "estimated_ahead": est.estimated_ahead,
            "total_level_size": est.total_level_size,
            "timestamp_ns": <int64_t>est.timestamp_ns,
            "confidence_bps": <int64_t>est.confidence_bps,
            "side": <int>est.side,
        }

    # -- Bulk access via typed memoryviews -----------------------------------

    def get_bid_prices(self, int instrument_id):
        """Return bid prices as a numpy int64 array (descending by price).

        Returns:
            np.ndarray[int64] of length bid_count.
        """
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return np.empty(0, dtype=np.int64)

        ob = <OrderBook*>self._books[instrument_id]
        cdef size_t n = ob.bid_count()
        if n == 0:
            return np.empty(0, dtype=np.int64)

        cdef const PriceLevel* levels = ob.bids()
        cdef np.ndarray[np.int64_t, ndim=1] out = np.empty(n, dtype=np.int64)
        cdef int64_t[:] view = out
        cdef size_t i
        for i in range(n):
            view[i] = levels[i].price
        return out

    def get_ask_prices(self, int instrument_id):
        """Return ask prices as a numpy int64 array (ascending by price).

        Returns:
            np.ndarray[int64] of length ask_count.
        """
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return np.empty(0, dtype=np.int64)

        ob = <OrderBook*>self._books[instrument_id]
        cdef size_t n = ob.ask_count()
        if n == 0:
            return np.empty(0, dtype=np.int64)

        cdef const PriceLevel* levels = ob.asks()
        cdef np.ndarray[np.int64_t, ndim=1] out = np.empty(n, dtype=np.int64)
        cdef int64_t[:] view = out
        cdef size_t i
        for i in range(n):
            view[i] = levels[i].price
        return out

    def get_bid_sizes(self, int instrument_id):
        """Return bid sizes as a numpy uint32 array (aligned with bid prices).

        Returns:
            np.ndarray[uint32] of length bid_count.
        """
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return np.empty(0, dtype=np.uint32)

        ob = <OrderBook*>self._books[instrument_id]
        cdef size_t n = ob.bid_count()
        if n == 0:
            return np.empty(0, dtype=np.uint32)

        cdef const PriceLevel* levels = ob.bids()
        cdef np.ndarray[np.uint32_t, ndim=1] out = np.empty(n, dtype=np.uint32)
        cdef size_t i
        for i in range(n):
            out[i] = levels[i].size
        return out

    def get_ask_sizes(self, int instrument_id):
        """Return ask sizes as a numpy uint32 array (aligned with ask prices).

        Returns:
            np.ndarray[uint32] of length ask_count.
        """
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return np.empty(0, dtype=np.uint32)

        ob = <OrderBook*>self._books[instrument_id]
        cdef size_t n = ob.ask_count()
        if n == 0:
            return np.empty(0, dtype=np.uint32)

        cdef const PriceLevel* levels = ob.asks()
        cdef np.ndarray[np.uint32_t, ndim=1] out = np.empty(n, dtype=np.uint32)
        cdef size_t i
        for i in range(n):
            out[i] = levels[i].size
        return out

    # -- Metadata ------------------------------------------------------------

    def bid_count(self, int instrument_id) -> int:
        """Number of active bid levels for an instrument."""
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return 0
        ob = <OrderBook*>self._books[instrument_id]
        return ob.bid_count()

    def ask_count(self, int instrument_id) -> int:
        """Number of active ask levels for an instrument."""
        cdef OrderBook* ob
        if instrument_id not in self._books:
            return 0
        ob = <OrderBook*>self._books[instrument_id]
        return ob.ask_count()

    @property
    def instrument_ids(self) -> list:
        """List of all instrument IDs with active books."""
        return list(self._books.keys())
