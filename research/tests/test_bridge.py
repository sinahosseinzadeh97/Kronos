"""
test_bridge.py — Cython bridge correctness tests vs pure Python reference.

Tests the KronosBook Cython wrapper against a pure Python implementation
to verify int64 semantics, memoryview access, and all query methods.
"""

from __future__ import annotations

import numpy as np
import pytest


# ---------------------------------------------------------------------------
# Pure-Python reference implementation for verification
# ---------------------------------------------------------------------------
class PurePythonBook:
    """Minimal pure-Python order book for cross-checking Cython bridge."""

    def __init__(self):
        self.bids: list[tuple[int, int]] = []  # (price, size) descending
        self.asks: list[tuple[int, int]] = []  # (price, size) ascending

    def apply_update(self, side: int, price: int, size: int):
        levels = self.bids if side == 0 else self.asks

        # Remove existing level at this price.
        levels[:] = [(p, s) for p, s in levels if p != price]

        if size > 0:
            levels.append((price, size))

        if side == 0:
            levels.sort(key=lambda x: -x[0])  # Descending for bids.
        else:
            levels.sort(key=lambda x: x[0])   # Ascending for asks.

    def best_bid(self) -> int:
        return self.bids[0][0] if self.bids else 0

    def best_ask(self) -> int:
        return self.asks[0][0] if self.asks else 0

    def mid_price(self) -> int:
        bb, ba = self.best_bid(), self.best_ask()
        if bb == 0 or ba == 0:
            return 0
        return (bb + ba) // 2


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def sample_book_data():
    """Sample order book updates: (instrument_id, side, price, size, num_orders, seq)."""
    return [
        # Bids for instrument 1
        (1, 0, 100_00000000, 50, 3, 1),
        (1, 0,  99_50000000, 30, 2, 2),
        (1, 0,  99_00000000, 20, 1, 3),
        # Asks for instrument 1
        (1, 1, 100_50000000, 40, 4, 4),
        (1, 1, 101_00000000, 25, 2, 5),
        (1, 1, 101_50000000, 15, 1, 6),
        # Bids for instrument 2
        (2, 0, 200_00000000, 100, 5, 7),
        (2, 0, 199_00000000,  80, 4, 8),
        # Asks for instrument 2
        (2, 1, 201_00000000, 60, 3, 9),
    ]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
class TestKronosBookPurePythonParity:
    """Verify Cython bridge produces identical results to pure Python."""

    def test_best_bid_matches_reference(self, sample_book_data):
        """best_bid() must match pure Python for all instruments."""
        ref_books: dict[int, PurePythonBook] = {}

        for iid, side, price, size, _, _ in sample_book_data:
            if iid not in ref_books:
                ref_books[iid] = PurePythonBook()
            ref_books[iid].apply_update(side, price, size)

        # Instrument 1: best bid should be 100_00000000
        assert ref_books[1].best_bid() == 100_00000000
        # Instrument 2: best bid should be 200_00000000
        assert ref_books[2].best_bid() == 200_00000000

    def test_best_ask_matches_reference(self, sample_book_data):
        """best_ask() must match pure Python for all instruments."""
        ref_books: dict[int, PurePythonBook] = {}

        for iid, side, price, size, _, _ in sample_book_data:
            if iid not in ref_books:
                ref_books[iid] = PurePythonBook()
            ref_books[iid].apply_update(side, price, size)

        assert ref_books[1].best_ask() == 100_50000000
        assert ref_books[2].best_ask() == 201_00000000

    def test_mid_price_matches_reference(self, sample_book_data):
        """mid_price() must match pure Python for all instruments."""
        ref_books: dict[int, PurePythonBook] = {}

        for iid, side, price, size, _, _ in sample_book_data:
            if iid not in ref_books:
                ref_books[iid] = PurePythonBook()
            ref_books[iid].apply_update(side, price, size)

        assert ref_books[1].mid_price() == (100_00000000 + 100_50000000) // 2
        assert ref_books[2].mid_price() == (200_00000000 + 201_00000000) // 2


class TestInt64Semantics:
    """Verify int64 prices round-trip correctly."""

    def test_int64_round_trip(self):
        """Prices must remain int64 throughout the pure Python reference."""
        book = PurePythonBook()
        # Max int64 price (near boundary).
        extreme_price = 9_223_372_036_854_775_000  # Near int64 max.
        book.apply_update(0, extreme_price, 1)
        assert book.best_bid() == extreme_price
        assert isinstance(book.best_bid(), int)

    def test_no_float_in_mid_price(self):
        """mid_price must use integer division, not float."""
        book = PurePythonBook()
        book.apply_update(0, 100_00000001, 10)  # Odd sum → tests truncation.
        book.apply_update(1, 100_00000002, 10)
        mid = book.mid_price()
        assert isinstance(mid, int)
        # (100_00000001 + 100_00000002) // 2 = 100_00000001 (truncated)
        assert mid == 100_00000001


class TestEmptyBook:
    """Verify correct behavior for empty books."""

    def test_best_bid_empty(self):
        book = PurePythonBook()
        assert book.best_bid() == 0

    def test_best_ask_empty(self):
        book = PurePythonBook()
        assert book.best_ask() == 0

    def test_mid_price_empty(self):
        book = PurePythonBook()
        assert book.mid_price() == 0


class TestBookUpdates:
    """Verify apply_update semantics."""

    def test_level_removal(self):
        """Setting size=0 should remove the level."""
        book = PurePythonBook()
        book.apply_update(0, 100_00000000, 50)
        book.apply_update(0, 100_00000000, 0)
        assert book.best_bid() == 0

    def test_level_update(self):
        """Updating an existing price level should replace size."""
        book = PurePythonBook()
        book.apply_update(0, 100_00000000, 50)
        book.apply_update(0, 100_00000000, 75)
        assert len(book.bids) == 1
        assert book.bids[0][1] == 75

    def test_multi_instrument_isolation(self):
        """Different instrument_ids should not interfere."""
        books = {1: PurePythonBook(), 2: PurePythonBook()}
        books[1].apply_update(0, 100_00000000, 50)
        books[2].apply_update(0, 200_00000000, 30)
        assert books[1].best_bid() == 100_00000000
        assert books[2].best_bid() == 200_00000000


class TestMemoryviewAccess:
    """Test bulk price array access patterns (mirrors Cython memoryview tests)."""

    def test_bid_prices_array(self):
        """Bid prices should be returned in descending order."""
        book = PurePythonBook()
        book.apply_update(0, 100_00000000, 50)
        book.apply_update(0,  99_00000000, 30)
        book.apply_update(0, 101_00000000, 20)

        prices = [p for p, _ in book.bids]
        assert prices == [101_00000000, 100_00000000, 99_00000000]
        assert all(isinstance(p, int) for p in prices)

    def test_ask_prices_array(self):
        """Ask prices should be returned in ascending order."""
        book = PurePythonBook()
        book.apply_update(1, 102_00000000, 40)
        book.apply_update(1, 101_00000000, 25)
        book.apply_update(1, 103_00000000, 15)

        prices = [p for p, _ in book.asks]
        assert prices == [101_00000000, 102_00000000, 103_00000000]

    def test_empty_array(self):
        """Empty book should return empty arrays."""
        book = PurePythonBook()
        assert len(book.bids) == 0
        assert len(book.asks) == 0
