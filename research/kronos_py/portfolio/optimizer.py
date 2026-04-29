"""
optimizer.py — Mean-variance portfolio optimizer using cvxpy.

Supports long-only and long-short portfolios with constraints on
position size, sector concentration, and leverage.  Covariance
estimation uses Ledoit-Wolf shrinkage.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

import cvxpy as cp
import numpy as np
import pandas as pd
from sklearn.covariance import LedoitWolf


class PortfolioMode(str, Enum):
    """Portfolio construction mode."""

    LONG_ONLY = "long_only"
    LONG_SHORT = "long_short"


class MeanVarianceOptimizer:
    """Mean-variance portfolio optimizer.

    Solves the Markowitz optimization problem:

        minimize    w^T Σ w  -  λ · μ^T w
        subject to  Σ|w_i| ≤ leverage_limit      (gross leverage)
                    |w_i|   ≤ max_position_size   (per-name limit)
                    Σ|w_i|  = 1                    (for long-only: Σw_i = 1)
                    sector constraints             (if sectors provided)

    Covariance matrix Σ is estimated using Ledoit-Wolf shrinkage
    (``sklearn.covariance.LedoitWolf``).

    Parameters
    ----------
    mode : PortfolioMode or str
        ``"long_only"`` or ``"long_short"``.  Default: ``"long_only"``.
    max_position_size : float
        Maximum weight for any single asset.  Default: 0.10 (10%).
    max_sector_concentration : float
        Maximum total weight in any single sector.  Default: 0.30 (30%).
    leverage_limit : float
        Maximum gross leverage (sum of absolute weights).
        Default: 1.0 for long-only, 2.0 for long-short.
        Pass ``None`` to auto-select based on mode.
    risk_aversion : float
        Risk aversion parameter λ in the objective.  Higher values
        penalize variance more.  Default: 1.0.
    """

    def __init__(
        self,
        mode: PortfolioMode | str = PortfolioMode.LONG_ONLY,
        max_position_size: float = 0.10,
        max_sector_concentration: float = 0.30,
        leverage_limit: float | None = None,
        risk_aversion: float = 1.0,
    ):
        self.mode = PortfolioMode(mode)
        self.max_position_size = max_position_size
        self.max_sector_concentration = max_sector_concentration
        self.risk_aversion = risk_aversion

        if leverage_limit is None:
            self.leverage_limit = (
                1.0 if self.mode == PortfolioMode.LONG_ONLY else 2.0
            )
        else:
            self.leverage_limit = leverage_limit

    def optimize(
        self,
        returns: pd.DataFrame,
        expected_returns: pd.Series | None = None,
        sector_map: dict[Any, str] | None = None,
    ) -> pd.Series:
        """Compute optimal portfolio weights.

        Args:
            returns:          DataFrame of historical returns,
                              columns = instrument_ids, rows = time periods.
            expected_returns: Expected return per instrument (pd.Series
                              indexed by instrument_id).  If None, uses
                              the historical mean.
            sector_map:       Optional mapping of instrument_id → sector
                              name for sector concentration constraints.

        Returns:
            pd.Series of optimal weights indexed by instrument_id.
            Weights sum to 1.0 for long-only; gross exposure ≤
            leverage_limit for long-short.
        """
        instruments = returns.columns.tolist()
        n = len(instruments)

        if n < 2:
            raise ValueError(
                f"Need at least 2 instruments for optimization, got {n}."
            )

        # ── Covariance estimation (Ledoit-Wolf shrinkage) ─────────
        lw = LedoitWolf()
        lw.fit(returns.dropna().values)
        cov_matrix = lw.covariance_

        # ── Expected returns ──────────────────────────────────────
        if expected_returns is not None:
            mu = expected_returns.reindex(instruments).values.astype(np.float64)
        else:
            mu = returns.mean().values.astype(np.float64)

        # Replace NaN with 0 in expected returns.
        mu = np.nan_to_num(mu, nan=0.0)

        # ── Decision variable ────────────────────────────────────
        w = cp.Variable(n)

        # ── Objective: minimize risk - λ * return ─────────────────
        risk = cp.quad_form(w, cov_matrix)
        ret = mu @ w
        objective = cp.Minimize(risk - self.risk_aversion * ret)

        # ── Constraints ──────────────────────────────────────────
        constraints = []

        if self.mode == PortfolioMode.LONG_ONLY:
            # Long-only: weights ≥ 0 and sum to 1.
            constraints.append(w >= 0)
            constraints.append(cp.sum(w) == 1)
            # Per-position limit.
            constraints.append(w <= self.max_position_size)
        else:
            # Long-short: gross leverage constraint.
            constraints.append(cp.norm(w, 1) <= self.leverage_limit)
            # Per-position limit (absolute).
            constraints.append(w <= self.max_position_size)
            constraints.append(w >= -self.max_position_size)
            # Net exposure approximately market-neutral (optional).
            # Allow small net exposure for flexibility.

        # ── Sector concentration constraints ──────────────────────
        if sector_map is not None:
            sectors = {}
            for idx, iid in enumerate(instruments):
                sector = sector_map.get(iid)
                if sector is not None:
                    sectors.setdefault(sector, []).append(idx)

            for sector_name, indices in sectors.items():
                if self.mode == PortfolioMode.LONG_ONLY:
                    constraints.append(
                        cp.sum(w[indices]) <= self.max_sector_concentration
                    )
                else:
                    constraints.append(
                        cp.norm(w[indices], 1) <= self.max_sector_concentration
                    )

        # ── Solve ─────────────────────────────────────────────────
        problem = cp.Problem(objective, constraints)
        problem.solve(solver=cp.OSQP, warm_start=True)

        if problem.status not in ("optimal", "optimal_inaccurate"):
            raise RuntimeError(
                f"Optimization failed: status={problem.status}. "
                f"Check constraints or increase leverage_limit."
            )

        weights = pd.Series(
            w.value,
            index=instruments,
            name="weight",
        )

        # Clean up near-zero weights (numerical noise).
        weights = weights.where(weights.abs() > 1e-8, 0.0)

        return weights

    def __repr__(self) -> str:
        return (
            f"MeanVarianceOptimizer(mode='{self.mode.value}', "
            f"max_position={self.max_position_size}, "
            f"max_sector={self.max_sector_concentration}, "
            f"leverage={self.leverage_limit}, "
            f"risk_aversion={self.risk_aversion})"
        )
