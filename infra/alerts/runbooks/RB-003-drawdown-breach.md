# RB-003 — Drawdown Circuit Breaker: Response and Recovery

**Severity:** WARNING (≥ 10%) / CRITICAL (≥ 15%)  
**Prometheus Alerts:** `KronosDrawdownWarning`, `KronosDrawdownCircuitBreakerTripped`  
**Trigger Metric:** `kronos_drawdown_pct`  
**Primary Contact:** Quantitative Engineer + Risk Officer  
**Last Reviewed:** 2026-04-28  

---

## What Is the Drawdown Circuit Breaker?

`PreTradeRiskChecker::drawdown_circuit_breaker()` reads `atomic<int64_t> intraday_pnl_`
(refreshed from Redis key `kronos:drawdown:intraday` every 1 ms) and returns
FAILED if `abs(pnl) >= max_drawdown` (configured in `RiskLimits::max_drawdown`).

When the circuit breaker is ACTIVE:
- `check_all()` returns `{false, RiskReasonCode::DRAWDOWN_BREACH}`
- Orders are dropped, not sent to venue
- `kronos_risk_check_failures_total{reason_code="DRAWDOWN_BREACH"}` is incremented
- The Grafana "Risk Check Failures" panel shows the event

The circuit breaker resets at market open (Redis value reset to 0 by EOD job).

---

## Alert Thresholds

| Alert | Threshold | Severity | Action |
|---|---|---|---|
| `KronosDrawdownWarning` | `kronos_drawdown_pct >= 10` | WARNING | Monitor closely, reduce size |
| `KronosDrawdownCircuitBreakerTripped` | `kronos_drawdown_pct >= 15` | CRITICAL | Orders auto-blocked |

---

## Immediate Response (WARNING — 10%)

1. **Verify the drawdown is real:**
   ```bash
   ./scripts/position_report.sh
   ```
   Check unrealized + realized P&L per strategy.

2. **Identify the contributing positions:**
   Look at the Grafana "Position Table" panel — sort by unrealized_pnl ascending.

3. **Review recent fills:**
   ```sql
   SELECT * FROM order_fills
   WHERE strategy_id = :strategy_id
     AND fill_ns > (EXTRACT(EPOCH FROM date_trunc('day', NOW())) * 1e9)::bigint
   ORDER BY fill_ns DESC LIMIT 50;
   ```

4. **Reduce position size:** Consider halving open orders manually or reducing
   strategy allocation in config.

5. **Check regime:** Is the strategy's signal appropriate for the current regime?
   ```bash
   redis-cli -h $REDIS_HOST -p $REDIS_PORT GET kronos:regime:current
   ```
   Metric: `kronos_regime_state` — check Grafana "Regime State" panel.

---

## Immediate Response (CRITICAL — 15%, Circuit Breaker Tripped)

When `KronosDrawdownCircuitBreakerTripped` fires:

**Step 1 — Confirm block is active:**
```bash
# All new orders should be blocked. Verify no new SENT transitions.
redis-cli -h $REDIS_HOST -p $REDIS_PORT GET kronos:drawdown:intraday
```

**Step 2 — Do NOT immediately close positions:**
Market orders to exit at worst drawdown moment often worsen loss.
Evaluate if positions are likely to recover vs. if there is a structural error.

**Step 3 — Assess cause:**

| Scenario | Indicator | Response |
|---|---|---|
| Market move (regime shift) | Multiple instruments down together | Hold / evaluate |
| Model error | Strategy alpha negative in backtests for this regime | Liquidate carefully |
| Bug / data issue | Unexpected fills, wrong instrument | Activate kill switch (RB-001) |
| Sequencing gap (stale prices) | Concurrent RB-002 alert | Kill switch immediately |

**Step 4 — If model error or data issue:**
```bash
./scripts/kill_switch.sh
```
Escalate to QE immediately.

**Step 5 — If market move:**
- Monitor for 15 minutes.
- Do not override circuit breaker without QE + FE sign-off.
- Coordinate with risk officer on partial liquidation if needed.

---

## Overriding the Circuit Breaker

**This requires dual sign-off: QE + FE.**

To manually reset (use with extreme caution):
```bash
# Reset intraday P&L in Redis to 0 (circuit breaker disarms).
# WARNING: This does NOT restore lost capital. Only use if certain
# that the drawdown figure is incorrect (e.g. data error).
redis-cli -h $REDIS_HOST -p $REDIS_PORT SET kronos:drawdown:intraday 0
```

Log the override with reason in the post-mortem document.

---

## Recovery Procedure

After the root cause is resolved:

1. [ ] Position review complete — no residual risk identified
2. [ ] QE has reviewed strategy P&L and signal quality for today
3. [ ] FE has confirmed no infrastructure issues
4. [ ] Redis drawdown reset is justified (or natural market recovery)
5. [ ] Kill switch cleared if activated (see RB-001)
6. [ ] Allocation reduced to 50% until Sharpe target met (see DEPLOYMENT_CHECKLIST.md)

---

## Post-Mortem Required

A drawdown breach at the CRITICAL level always requires a post-mortem document:

- Time of breach, peak drawdown, recovery time
- Contributing positions
- Root cause (model / market / data / infrastructure)
- Action taken
- Changes required before next trading day

---

## Related Runbooks

- RB-001: Kill switch — activate if circuit breaker trip is due to data/model error
- RB-002: Sequence gap — stale book can cause phantom drawdowns
- RB-004: Fill divergence — adverse selection may co-occur
