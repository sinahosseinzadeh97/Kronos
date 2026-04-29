# DEPLOYMENT_CHECKLIST.md — Kronos First Live Run

**System:** Project Kronos — Full-Stack Quantitative Execution System  
**Version:** Phase 5.0  
**Checklist Owner:** Founding Engineer (FE)  
**Review Required:** QE + FE sign-off on each phase gate  

---

> [!IMPORTANT]
> This checklist is **mandatory**. No step may be skipped.  
> Each gate requires physical sign-off (initials + timestamp) from both QE and FE.  
> Skipping any step — especially shadow mode — has caused live losses at multiple
> hedge funds due to undetected feed differences. See note on Step 2.

---

## Pre-Flight Requirements

Before beginning Step 1, confirm all of the following:

- [ ] Phase 0–4 complete (see `docs/PHASE_STATUS.md`)
- [ ] All Kronos services healthy: ClickHouse, TimescaleDB, Redis, Prometheus, Grafana
- [ ] Grafana dashboard `kronos_live.json` imported and showing live data
- [ ] Prometheus scraping Kronos metrics (verify `kronos_kill_switch_status` present)
- [ ] All 4 alerting rules loaded: `infra/alerts/alerting_rules.yml`
- [ ] `scripts/kill_switch.sh` tested: runs in < 100 ms, write verified
- [ ] All runbooks read and understood: RB-001 through RB-004
- [ ] On-call rotation established (who to page if alert fires at 3 AM)

---

## Step 1 — Walk-Forward Validation

**Requirement:** Strategy must pass `walk_forward_runner.py` without raising
`DeploymentGateError`.

```bash
cd research/backtest
python walk_forward_runner.py --strategy <STRATEGY_NAME> --config <CONFIG_FILE>
```

Expected output:
```
[GATE] Walk-forward validation PASSED.
[GATE] Sharpe: X.XX | Max Drawdown: X.XX% | Overfitting Score: X.XX
[GATE] DeploymentGateError: NOT raised. Strategy cleared for next phase.
```

**If `DeploymentGateError` is raised:**
- The strategy MUST NOT proceed to live trading.
- Return to Phase 3/4 for research and recalibration.
- This gate is enforced in `OrderManager` — the order manager references
  this constraint in `order_manager.cpp`.

**Sign-off:**
- [ ] QE sign-off: _____________ Date/Time: _____________
- [ ] FE sign-off: _____________ Date/Time: _____________

---

## Step 2 — Shadow Mode (24-Hour Minimum)

> [!CAUTION]
> **Shadow mode is NOT optional. Do not skip this step.**
>
> Skipping shadow mode has caused live losses at multiple hedge funds due to
> undetected differences between:
> - Backtested feed data vs. live feed format or precision
> - Simulated latency vs. real network topology latency
> - Corporate action handling differences in live data
> - Redis/ClickHouse state not matching assumed initial conditions
>
> The 24-hour minimum exists because intraday effects (open, close, lunchtime
> regime shifts) must all be observed before committing capital.

**What shadow mode means:**
- Kronos kernels run fully with live market data
- Signals are generated and order decisions are made
- **No real orders are sent to any venue** (gateway stub returns synthetic ACK)
- All order events, fills (simulated), and P&L are logged normally
- Grafana dashboard shows "shadow P&L" (paper only)

**Setup:**
```bash
# Set shadow mode flag — gateway ignores actual venue submission.
redis-cli -h $REDIS_HOST -p $REDIS_PORT SET kronos:mode shadow

# Verify kill switch is CLEAR (required even in shadow mode).
redis-cli -h $REDIS_HOST -p $REDIS_PORT GET kronos:kill_switch
# Expected: 0 or (nil)
```

**Duration:** Minimum 24 hours. Recommended 3–5 days if time allows.

**Review criteria (must all pass):**
- [ ] Signal generation matches backtested expectations (within 5% of historical rate)
- [ ] No sequence gaps observed (if any: diagnose before proceeding)
- [ ] Simulated P&L is positive or flat over the 24h window
- [ ] No self-trade events detected
- [ ] Kill switch background thread polling Redis successfully (check logs)
- [ ] All 4 alert rules fire correctly on synthetic test events
- [ ] Feed data matches expected format (tick schema matches FlatBuffers schema)
- [ ] No `DeploymentGateError` cross-reference violations in order_manager logs

**Sign-off:**
- [ ] QE sign-off: _____________ Date/Time: _____________
- [ ] FE sign-off: _____________ Date/Time: _____________

---

## Step 3 — Paper Trading (5 Business Days)

**What paper trading means:**
- Real orders are sent to **exchange sandbox / UAT environment**
- Orders are acknowledged by exchange test systems
- No real money changes hands
- All order lifecycle events logged to TimescaleDB normally
- Grafana shows "paper P&L"

**Setup:**
```bash
# Switch to paper mode — gateway targets sandbox endpoints.
redis-cli -h $REDIS_HOST -p $REDIS_PORT SET kronos:mode paper

# Verify venue gateway configs point to sandbox URLs.
grep -r "sandbox\|uat\|paper" infra/docker/
```

**Duration:** 5 full business days (Mon–Fri, full trading hours).

**Review criteria (must all pass):**
- [ ] Fill rates match shadow mode predictions (within 20% — see RB-004)
- [ ] Order lifecycle: PENDING → SENT → ACKED → FILLED all observed
- [ ] SmartOrderRouter routing decisions logged with score breakdowns
- [ ] No `KILL_SWITCH` or `DRAWDOWN_BREACH` risk check failures
- [ ] Latency P99 < 500 ns for order book updates (Grafana histogram panel)
- [ ] Position report (`scripts/position_report.sh`) accurate vs TimescaleDB
- [ ] kill_switch.sh tested in paper environment (activates and clears correctly)
- [ ] TimescaleDB order audit log complete (no gaps in state transitions)

**Sign-off:**
- [ ] QE sign-off: _____________ Date/Time: _____________
- [ ] FE sign-off: _____________ Date/Time: _____________

---

## Step 4 — Live Capital: 10% Allocation

**What this means:**
- Switch to live venue endpoints (not sandbox)
- Real orders with real capital
- **Allocation: 10% of target capital**

**Setup:**
```bash
# Switch to live mode.
redis-cli -h $REDIS_HOST -p $REDIS_PORT SET kronos:mode live

# Set allocation to 10% in strategy config.
# (Update kronos:strategy:<id>:allocation_pct in Redis or config file)

# Verify kill switch is CLEAR before proceeding.
./scripts/kill_switch.sh --check  # (or manually GET the key)
redis-cli -h $REDIS_HOST -p $REDIS_PORT GET kronos:kill_switch
# Must be: 0 or (nil)
```

**Monitoring requirements (first 48 hours):**
- On-call engineer must be available 24/7 for first 48 hours
- Grafana dashboard open and refreshing every 1 second
- Slack alerts connected to all 4 Prometheus alerting rules
- `position_report.sh` run every 30 minutes during trading hours

**Abort criteria (activate kill switch immediately):**
- Any sequence gap alert fires (RB-002)
- Drawdown warning fires (>10%) — RB-003
- Fill rate divergence >20% — RB-004
- Any unexpected order state (REJECTED from venue without expected reason)
- Any self-trade detection (SELF_TRADE risk check failure)

**Sign-off:**
- [ ] QE sign-off: _____________ Date/Time: _____________
- [ ] FE sign-off: _____________ Date/Time: _____________

---

## Step 5 — Scale to 50% Allocation

**Prerequisite:** 10 consecutive trading days at 10% allocation with NO:
- Drawdown breach (RB-003)
- Sustained sequence gaps (RB-002 critical)
- Fill divergence > 20% (RB-004)
- Manual kill switch activation

**Review criteria:**
- [ ] 10 trading days completed at 10% allocation
- [ ] Realized Sharpe (intraday) ≥ walk-forward minimum threshold
- [ ] Maximum single-day drawdown < 8% (well below 15% circuit breaker)
- [ ] Fill rates within 15% of model expectations consistently
- [ ] No anomalous order patterns (review all REJECTED / CANCELLED orders)
- [ ] Infra stability: no service restarts, Redis latency < 5 ms

**Setup:**
```bash
# Update allocation to 50%.
redis-cli -h $REDIS_HOST -p $REDIS_PORT SET kronos:strategy:<id>:allocation_pct 50
```

**Sign-off:**
- [ ] QE sign-off: _____________ Date/Time: _____________
- [ ] FE sign-off: _____________ Date/Time: _____________

---

## Step 6 — Scale to 100% Allocation

**Prerequisite:** 30 calendar days at 50% allocation meeting **all** of:
- Realized Sharpe ratio ≥ target (defined in strategy configuration)
- Zero drawdown circuit breaker trips
- Zero manual kill switch activations due to model/data issues
- Fill rate divergence < 15% average over the 30-day period
- No open bug reports with severity ≥ HIGH in the issue tracker

**Final review:**
- [ ] 30-day performance report prepared by QE
- [ ] Infrastructure reliability report prepared by FE
- [ ] Risk officer sign-off obtained
- [ ] Rollback plan documented (how to scale back to 50% within 60 seconds)

**Setup:**
```bash
redis-cli -h $REDIS_HOST -p $REDIS_PORT SET kronos:strategy:<id>:allocation_pct 100
```

**Sign-off:**
- [ ] QE sign-off: _____________ Date/Time: _____________
- [ ] FE sign-off: _____________ Date/Time: _____________
- [ ] Risk Officer sign-off: _____________ Date/Time: _____________

---

## Emergency Contacts

| Role | Contact | Availability |
|---|---|---|
| Founding Engineer (FE) | [FILL IN] | 24/7 during Steps 4–6 |
| Quantitative Engineer (QE) | [FILL IN] | 24/7 during Steps 4–6 |
| Risk Officer | [FILL IN] | Business hours + on-call |
| Infrastructure | [FILL IN] | On-call rotation |

---

## Related Documents

- `docs/PHASE_STATUS.md` — Phase completion status
- `infra/alerts/alerting_rules.yml` — Prometheus alert definitions
- `infra/alerts/runbooks/RB-001-kill-switch.md`
- `infra/alerts/runbooks/RB-002-sequence-gap.md`
- `infra/alerts/runbooks/RB-003-drawdown-breach.md`
- `infra/alerts/runbooks/RB-004-fill-divergence.md`
- `research/backtest/walk_forward_runner.py` — DeploymentGateError gate
