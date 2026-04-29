# RB-001 — Kill Switch: Activation and Recovery

**Severity:** CRITICAL  
**Prometheus Alert:** `KronosKillSwitchActive`  
**Trigger Metric:** `kronos_kill_switch_status == 1`  
**Primary Contact:** Trading Operations on-call  
**Last Reviewed:** 2026-04-28  

---

## What Is the Kill Switch?

The Kronos kill switch is a single Redis key (`kronos:kill_switch`) that,
when set to `1`, causes all running Kronos kernels to immediately block
submission of new orders. The check is performed by
`PreTradeRiskChecker::kill_switch_check()`, which reads an `atomic<bool>`
refreshed every **1 ms** by a background thread polling Redis.

**Design principle:** The kill switch always fails safe.
If Redis is unreachable on startup, the kernel defaults to kill switch = ACTIVE
and will not send orders until Redis confirms it is cleared.

---

## When to Activate

Activate the kill switch immediately if **any** of the following are true:

- [ ] Abnormal P&L velocity (loss exceeding $X in < Y minutes — see trading plan)
- [ ] Observed self-trade or wash trade
- [ ] Market data feed appears stale or corrupted (see RB-002)
- [ ] Venue reports exchange-side issues affecting order routing
- [ ] Suspected infrastructure breach or unauthorized process activity
- [ ] Drawdown circuit breaker fires AND automatic block seems insufficient
- [ ] On-call instruction from risk officer or senior trader

> **Do not wait.** If you are unsure, activate first. Resuming later is safer
> than allowing a runaway strategy to accumulate losses.

---

## How to Activate

### Automated (preferred)

```bash
./scripts/kill_switch.sh
```

This sets `kronos:kill_switch = 1` in Redis with a 24-hour TTL,
verifies the write, and prints elapsed time. Must complete in < 100 ms.

### Manual (Redis CLI)

```bash
redis-cli -h $REDIS_HOST -p $REDIS_PORT SET kronos:kill_switch 1 EX 86400
```

**This works even if the C++ kernel process is down.**
The kernel polls Redis on restart and will not send orders until cleared.

---

## Confirming Activation

Within 2 ms of setting the key, all running kernels' kill switch atomics
will update. Confirm via:

```bash
# Check Redis key.
redis-cli -h $REDIS_HOST -p $REDIS_PORT GET kronos:kill_switch

# Check Grafana: "Kill Switch" stat panel → should show RED "ACTIVE".
# Metric: kronos_kill_switch_status == 1

# Verify no new orders in TimescaleDB order audit log.
# (check order_state_transitions for no SENT events after timestamp)
```

---

## Recovery: Clearing the Kill Switch

**Do NOT clear the kill switch without explicit approval from:**
- [ ] QE (Quantitative Engineer) sign-off
- [ ] FE (Founding Engineer) sign-off

Steps before clearing:

1. Identify and document root cause of activation.
2. Verify the triggering condition is resolved.
3. If triggered by drawdown: confirm drawdown has stabilized.
4. If triggered by sequence gaps: confirm feed integrity (see RB-002).
5. Consider reducing allocation before resuming (see DEPLOYMENT_CHECKLIST.md).

To clear:

```bash
redis-cli -h $REDIS_HOST -p $REDIS_PORT SET kronos:kill_switch 0
```

Verify on Grafana: `kronos_kill_switch_status == 0` → GREEN "CLEAR".

---

## Escalation Path

| Time Since Alert | Action |
|---|---|
| T+0 | Run `kill_switch.sh`. Notify #trading-alerts Slack. |
| T+5 min | Page senior trader / risk officer. |
| T+15 min | Page CTO if no resolution. |

---

## Related Runbooks

- RB-002: Sequence gaps → may trigger manual kill switch
- RB-003: Drawdown breach → automatic circuit breaker, may require manual kill switch
- RB-004: Fill divergence → investigate before clearing kill switch
