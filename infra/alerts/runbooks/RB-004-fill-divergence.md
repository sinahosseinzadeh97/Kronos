# RB-004 — Fill Rate Divergence: Actual vs Model

**Severity:** WARNING (> 20%) / CRITICAL (> 40%)  
**Prometheus Alerts:** `KronosFillRateDivergence`, `KronosFillRateDivergenceCritical`  
**Trigger Metrics:** `kronos_fill_rate_actual`, `kronos_fill_rate_expected`  
**Primary Contact:** Quantitative Engineer  
**Last Reviewed:** 2026-04-28  

---

## What Is Fill Rate Divergence?

The Kronos fill simulator (Phase 4) estimates fill probability using queue
position data from `OrderBook::estimate_queue_position()`. This expected fill
rate is exported as `kronos_fill_rate_expected`.

`kronos_fill_rate_actual` measures fills / orders_sent over a rolling window.

**Divergence** = `|actual - expected|`.

A divergence > 20% sustained for 5 minutes indicates one of:
1. **Queue position model is wrong** — underestimating queue depth
2. **Adverse selection** — we are consistently last in queue at unfavorable prices
3. **Venue-side change** — maker/taker ratio shift, new participant behavior
4. **Sequence gaps corrupted the book** — stale queue estimates (see RB-002)
5. **Strategy over-optimized** — walk-forward leakage not detected in backtesting

---

## Alert Thresholds

| Alert | Threshold | Duration | Severity |
|---|---|---|---|
| `KronosFillRateDivergence` | > 20% divergence | 5 min | WARNING |
| `KronosFillRateDivergenceCritical` | > 40% divergence | 2 min | CRITICAL |

---

## Immediate Response (WARNING — >20%)

**Step 1 — Identify affected strategy and venue:**

```bash
# From Grafana: "Fill Rate: Actual vs Expected" panel.
# Check labels: strategy_id, venue_id.
```

**Step 2 — Determine direction:**

- **Actual < Expected:** We are getting filled less than the model predicts.
  → Model overestimates queue priority. May be getting back-run.
  
- **Actual > Expected:** We are getting filled more than the model predicts.
  → Possible hidden liquidity (OK) or aggressive price movement filling us.

**Step 3 — Review recent fills:**

```sql
SELECT venue_id, COUNT(*) as fills, SUM(fill_qty) as total_qty
FROM order_fills
WHERE strategy_id = :strategy_id
  AND fill_ns > (NOW() - INTERVAL '10 minutes')::bigint * 1e9
GROUP BY venue_id;
```

**Step 4 — Check queue position estimates:**

```sql
-- Are queue position confidence_bps declining?
SELECT AVG(confidence_bps), MIN(confidence_bps), MAX(confidence_bps)
FROM queue_position_log
WHERE strategy_id = :strategy_id
  AND timestamp_ns > :ten_min_ago;
```

**Step 5 — Check for concurrent RB-002 (sequence gaps):**
If sequence gaps are present, the queue estimates are unreliable.
Activate kill switch (RB-001) if both alerts fire simultaneously.

**Step 6 — Reduce order size by 50%** while investigating.
Less exposure while the model is unreliable.

---

## Immediate Response (CRITICAL — >40%)

At 40% divergence, the fill model is fundamentally unreliable.

1. **Activate kill switch:**
   ```bash
   ./scripts/kill_switch.sh
   ```
   See RB-001.

2. **Escalate to QE immediately.** This level of divergence requires model review.

3. **Do NOT resume trading** until root cause is identified and model is
   recalibrated or replaced.

---

## Root Cause Analysis

### Hypothesis 1: Queue Position Model Degradation

The Phase 4 `QueuePositionEstimate` uses `kMaxLevels = 20` and the
`confidence_bps` heuristic. If market microstructure changes:

- Check `confidence_bps` trend: `< 8000` = uncertain estimate
- Re-calibrate using recent intraday data via Phase 4 walk-forward framework
- Do not deploy recalibrated model without passing `walk_forward_runner.py`

### Hypothesis 2: Adverse Selection

Check P&L vs fills:

```sql
-- Is P&L positive or negative relative to fill timing?
SELECT fill_price - LAG(fill_price) OVER (ORDER BY fill_ns) as price_move_after_fill
FROM order_fills
WHERE strategy_id = :strategy_id
ORDER BY fill_ns DESC LIMIT 100;
```

If price consistently moves against us after fills, we are being adversely selected.
Review signal timing and order pricing in conjunction with QE.

### Hypothesis 3: Venue Change

- Check venue fee schedule changes (taker fee increase → fewer fills is rational)
- Check venue rule changes (speed bump implementations, etc.)
- Verify `VenueConfig::taker_fee_bps` in `SmartOrderRouter` is current
- Verify `VenueMarketState::fill_probability_bps` reflects actual historical data

---

## Model Recalibration Process

1. Extract recent fill data from TimescaleDB.
2. Re-run Phase 3 / Phase 4 analysis with updated parameters.
3. Pass `walk_forward_runner.py` gate — `DeploymentGateError` must NOT be raised.
4. QE reviews walk-forward results.
5. FE signs off on deployment.
6. Deploy with 10% allocation (see DEPLOYMENT_CHECKLIST.md Step 4).

---

## Recovery

- [ ] Root cause identified and documented
- [ ] Model recalibrated (if model error) — walk_forward passed
- [ ] Divergence < 10% for 30 consecutive minutes in paper/shadow mode
- [ ] QE sign-off
- [ ] FE sign-off
- [ ] Kill switch cleared (RB-001)

---

## Related Runbooks

- RB-001: Kill switch — mandatory at CRITICAL divergence
- RB-002: Sequence gap — may cause stale queue estimates
- RB-003: Drawdown breach — adverse selection leads to drawdown
