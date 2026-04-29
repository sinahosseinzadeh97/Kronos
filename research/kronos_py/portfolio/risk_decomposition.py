"""
risk_decomposition.py — Barra-style factor risk decomposition.

Decomposes portfolio risk into factor contributions using cross-sectional
regression.  Factors: market beta, sector, style (momentum, value, quality).
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from sklearn.linear_model import LinearRegression


class RiskDecomposition:
    """Barra-style factor risk decomposition.

    Decomposes portfolio variance into factor contributions using
    the framework:

        r_i = Σ_k (β_ik · f_k) + ε_i

    where ``r_i`` is the return of asset *i*, ``β_ik`` is the exposure
    of asset *i* to factor *k*, ``f_k`` is the factor return, and
    ``ε_i`` is the idiosyncratic return.

    Portfolio risk is then:

        σ²_p = w^T B F B^T w + w^T D w

    where ``B`` is the exposure matrix, ``F`` is the factor covariance
    matrix, and ``D`` is the diagonal idiosyncratic variance matrix.

    Marginal risk contribution of factor *k*:

        MRC_k = (B^T w)_k · (F · B^T w)_k / σ_p

    Parameters
    ----------
    factor_names : list of str
        Names of the factors.  Default covers a basic Barra-style model:
        ``["market", "momentum", "value", "quality"]``.
    """

    DEFAULT_FACTORS = ["market", "momentum", "value", "quality"]

    def __init__(self, factor_names: list[str] | None = None):
        self.factor_names = factor_names or self.DEFAULT_FACTORS

    def decompose(
        self,
        returns: pd.DataFrame,
        factor_returns: pd.DataFrame,
        weights: pd.Series,
        sector_map: dict[Any, str] | None = None,
    ) -> pd.DataFrame:
        """Decompose portfolio risk into factor contributions.

        Args:
            returns:        (T, N) DataFrame of asset returns.
                            Columns = instrument_ids.
            factor_returns: (T, K) DataFrame of factor returns.
                            Columns must match ``factor_names``.
            weights:        (N,) Series of portfolio weights,
                            indexed by instrument_id.
            sector_map:     Optional instrument_id → sector mapping.
                            If provided, adds sector factors to the
                            decomposition.

        Returns:
            pd.DataFrame with columns:
              - ``factor``: factor name
              - ``exposure``: portfolio exposure to the factor
              - ``marginal_risk_contribution``: MRC in portfolio vol units
              - ``pct_contribution``: percentage of total risk explained
        """
        instruments = returns.columns.tolist()
        w = weights.reindex(instruments).fillna(0.0).values.astype(np.float64)

        # ── Cross-sectional regression to get exposures ───────────
        # For each asset, regress its returns on factor returns.
        factor_cols = [c for c in factor_returns.columns if c in self.factor_names]

        if not factor_cols:
            raise ValueError(
                f"No matching factors found. factor_returns columns: "
                f"{list(factor_returns.columns)}, expected: {self.factor_names}."
            )

        F = factor_returns[factor_cols].dropna().values.astype(np.float64)
        common_idx = returns.index.intersection(factor_returns[factor_cols].dropna().index)
        R = returns.loc[common_idx].values.astype(np.float64)
        F_aligned = factor_returns[factor_cols].loc[common_idx].values.astype(np.float64)

        n_assets = R.shape[1]
        n_factors = len(factor_cols)

        # B: (N, K) exposure matrix — one regression per asset.
        B = np.zeros((n_assets, n_factors), dtype=np.float64)
        residuals = np.zeros_like(R)

        for i in range(n_assets):
            mask = ~np.isnan(R[:, i])
            if mask.sum() < n_factors + 1:
                continue
            reg = LinearRegression(fit_intercept=True)
            reg.fit(F_aligned[mask], R[mask, i])
            B[i, :] = reg.coef_
            residuals[mask, i] = R[mask, i] - reg.predict(F_aligned[mask])

        # ── Factor covariance matrix ──────────────────────────────
        F_cov = np.cov(F_aligned, rowvar=False)
        if F_cov.ndim == 0:
            F_cov = F_cov.reshape(1, 1)

        # ── Idiosyncratic variance (diagonal) ────────────────────
        D = np.diag(np.var(residuals, axis=0))

        # ── Portfolio factor exposures ────────────────────────────
        # Portfolio exposure to each factor: B^T w
        port_factor_exposure = B.T @ w  # (K,)

        # ── Portfolio variance decomposition ──────────────────────
        # Factor variance: (B^T w)^T F (B^T w)
        factor_var = port_factor_exposure @ F_cov @ port_factor_exposure
        # Idiosyncratic variance: w^T D w
        idio_var = w @ D @ w
        # Total variance
        total_var = factor_var + idio_var
        total_vol = np.sqrt(max(total_var, 1e-16))

        # ── Marginal risk contributions per factor ────────────────
        # MRC_k = exposure_k * (F @ exposure)_k / total_vol
        F_times_exposure = F_cov @ port_factor_exposure
        mrc_factors = port_factor_exposure * F_times_exposure / total_vol

        # ── Build output ──────────────────────────────────────────
        rows = []
        for k, fname in enumerate(factor_cols):
            pct = (mrc_factors[k] / total_vol * 100) if total_vol > 0 else 0.0
            rows.append(
                {
                    "factor": fname,
                    "exposure": port_factor_exposure[k],
                    "marginal_risk_contribution": mrc_factors[k],
                    "pct_contribution": pct,
                }
            )

        # ── Sector decomposition (if provided) ───────────────────
        if sector_map is not None:
            sector_exposure = self._compute_sector_exposure(
                instruments, w, sector_map
            )
            for sector_name, exposure in sector_exposure.items():
                rows.append(
                    {
                        "factor": f"sector:{sector_name}",
                        "exposure": exposure,
                        "marginal_risk_contribution": np.nan,  # Approx only.
                        "pct_contribution": np.nan,
                    }
                )

        # ── Idiosyncratic (residual) ─────────────────────────────
        idio_mrc = idio_var / total_vol if total_vol > 0 else 0.0
        idio_pct = (idio_mrc / total_vol * 100) if total_vol > 0 else 0.0
        rows.append(
            {
                "factor": "idiosyncratic",
                "exposure": np.nan,
                "marginal_risk_contribution": idio_mrc,
                "pct_contribution": idio_pct,
            }
        )

        result = pd.DataFrame(rows)
        return result

    @staticmethod
    def _compute_sector_exposure(
        instruments: list, weights: np.ndarray, sector_map: dict
    ) -> dict[str, float]:
        """Compute portfolio exposure per sector.

        Returns:
            Dict mapping sector name → total weight in that sector.
        """
        sector_weights: dict[str, float] = {}
        for idx, iid in enumerate(instruments):
            sector = sector_map.get(iid, "unknown")
            sector_weights[sector] = sector_weights.get(sector, 0.0) + weights[idx]
        return sector_weights

    def __repr__(self) -> str:
        return f"RiskDecomposition(factors={self.factor_names})"
