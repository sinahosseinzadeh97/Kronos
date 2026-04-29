"""
transaction_costs.py -- Integer-only transaction cost model for Kronos.

HARD CONSTRAINT: All intermediate values stay as int64.
No float conversion at any point in the computation path.

All monetary values are in price units * 10^8 (matching the Kronos
fixed-point representation).

Components:
  1. Exchange fees       -- venue-specific maker/taker fees
  2. Bid-ask spread cost -- half-spread crossing cost
  3. Market impact       -- Almgren-Chriss temporary + permanent impact
  4. Borrow cost         -- for short positions only (annualized)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

PRICE_SCALE: int = 100_000_000
BPS_SCALE: int = PRICE_SCALE // 10_000  # 10_000
_TRADING_DAYS_PER_YEAR: int = 252
_DEFAULT_BORROW_RATE_BPS: int = 50

_DEFAULT_EXCHANGE_FEES: dict[str, dict[int, int]] = {
    "XNAS": {0: 3 * BPS_SCALE, 1: 3 * BPS_SCALE},
    "XNYS": {0: 2 * BPS_SCALE, 1: 2 * BPS_SCALE},
    "XCHI": {0: 3 * BPS_SCALE, 1: 3 * BPS_SCALE},
    "BATS": {0: 2 * BPS_SCALE, 1: 3 * BPS_SCALE},
    "DEFAULT": {0: 3 * BPS_SCALE, 1: 3 * BPS_SCALE},
}


def _isqrt(n: int) -> int:
    """Integer square root via Newton's method. No float conversion."""
    if n < 0:
        raise ValueError(f"isqrt requires non-negative input, got {n}")
    if n == 0:
        return 0
    x = n
    y = (x + 1) // 2
    while y < x:
        x = y
        y = (x + n // x) // 2
    return x


@dataclass
class TransactionCostModel:
    """Four-component transaction cost model.  All int64, no floats.

    Parameters
    ----------
    eta_bps : int
        Almgren-Chriss temporary impact coefficient (basis points).
    gamma_bps : int
        Almgren-Chriss permanent impact coefficient (basis points).
    borrow_rate_bps : int
        Annualized borrow rate in bps for short positions.
    """

    eta_bps: int = 10
    gamma_bps: int = 5
    exchange_fee_schedule: dict[str, dict[int, int]] = field(
        default_factory=lambda: dict(_DEFAULT_EXCHANGE_FEES)
    )
    borrow_rate_bps: int = _DEFAULT_BORROW_RATE_BPS

    def exchange_fees(self, venue: str, side: int, qty: int) -> int:
        """Exchange fees for a trade. Returns int64."""
        schedule = self.exchange_fee_schedule.get(
            venue,
            self.exchange_fee_schedule.get("DEFAULT", {0: 0, 1: 0}),
        )
        fee_per_unit: int = schedule.get(side, 0)
        cost: int = (fee_per_unit * qty) // PRICE_SCALE
        return cost

    def bid_ask_spread_cost(self, spread_bps: int, qty: int) -> int:
        """Half-spread crossing cost. Returns int64."""
        cost: int = (spread_bps * qty) // 20_000
        return cost

    def market_impact(self, qty: int, adv: int, side: int) -> int:
        """Almgren-Chriss temporary + permanent impact. Returns int64."""
        if adv <= 0:
            return qty  # 100% penalty for illiquid instruments

        participation_scaled: int = (qty * PRICE_SCALE) // adv

        # Temporary: eta * participation_rate
        temp_impact: int = (self.eta_bps * participation_scaled) // 10_000

        # Permanent: gamma * sqrt(participation_rate)
        sqrt_part: int = _isqrt(participation_scaled)
        perm_scaled: int = sqrt_part * 10_000
        perm_impact: int = (self.gamma_bps * perm_scaled) // (10_000 * PRICE_SCALE)

        total: int = ((temp_impact + perm_impact) * qty) // PRICE_SCALE
        return total

    def borrow_cost(self, instrument_id: int, qty: int, holding_days: int) -> int:
        """Borrow cost for short positions only. Returns 0 for longs."""
        if qty >= 0:
            return 0
        abs_qty: int = -qty
        numerator: int = abs_qty * self.borrow_rate_bps * holding_days
        denominator: int = 10_000 * _TRADING_DAYS_PER_YEAR
        cost: int = numerator // denominator
        return cost

    def total_cost(
        self, venue: str, side: int, qty: int, spread_bps: int,
        adv: int, instrument_id: int = 0, holding_days: int = 0,
    ) -> int:
        """Sum all four cost components. Returns int64."""
        fees: int = self.exchange_fees(venue, side, qty)
        spread: int = self.bid_ask_spread_cost(spread_bps, qty)
        impact: int = self.market_impact(qty, adv, side)
        borrow: int = 0
        if side == 1 and holding_days > 0:
            borrow = self.borrow_cost(instrument_id, -qty, holding_days)
        total: int = fees + spread + impact + borrow
        return total
