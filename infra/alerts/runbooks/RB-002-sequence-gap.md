# RB-002 — Sequence Gap: Market Data Feed Integrity

**Severity:** WARNING (isolated gaps) / CRITICAL (sustained gaps)  
**Prometheus Alerts:** `KronosSequenceGapDetected`, `KronosSequenceGapSustained`  
**Trigger Metric:** `kronos_sequence_gap_count`  
**Primary Contact:** Infrastructure / Market Data on-call  
**Last Reviewed:** 2026-04-28  

---

## What Is a Sequence Gap?

The Kronos UDP market data receiver (`core/src/network/`) tracks the sequence
number in each arriving packet. If `current_seq != expected_seq`, a gap is
detected, `kronos_sequence_gap_count` is incremented, and a gap event is
logged.

**Why gaps matter:** A gap means one or more market data packets were lost or
reordered. The order book is now in an **inconsistent state**. Trading on a
stale book can cause:

- Incorrect price_sanity_check thresholds
- Order submission at prices that no longer exist
- Apparent position divergence after fills

---

## Alert Levels

| Alert | Condition | Severity |
|---|---|---|
| `KronosSequenceGapDetected` | `rate(kronos_sequence_gap_count[30s]) > 0` for 30s | WARNING |
| `KronosSequenceGapSustained` | `rate(kronos_sequence_gap_count[60s]) > 10/min` for 60s | CRITICAL |

---

## Immediate Response (WARNING)

1. **Identify affected feed:**
   Check Grafana "Sequence Gap Events" panel → note `venue_id` and `feed_id` labels.

2. **Check gap count magnitude:**
   ```bash
   redis-cli -h $REDIS_HOST -p $REDIS_PORT GET kronos:feed:gap_count:<venue_id>
   ```
   - 1–5 gaps: likely transient UDP loss. Monitor.
   - > 5 gaps/min: proceed to recovery.

3. **Check feed source:**
   ```bash
   # Verify UDP feed is transmitting.
   tcpdump -i any -n udp port <FEED_PORT> -c 20
   ```

4. **Trigger snapshot recovery (if available):**
   The UDP receiver supports gap recovery by requesting a full book snapshot
   from the venue's TCP recovery channel. This is done automatically if the
   gap count exceeds `kGapRecoveryThreshold` (configured at startup).

   To trigger manually:
   ```bash
   redis-cli -h $REDIS_HOST -p $REDIS_PORT PUBLISH kronos:cmd "SNAPSHOT:<venue_id>"
   ```

---

## Immediate Response (CRITICAL — Sustained Gaps)

When `KronosSequenceGapSustained` fires, the order book is likely stale.

1. **Activate kill switch immediately:**
   ```bash
   ./scripts/kill_switch.sh
   ```
   See RB-001. Do not submit new orders with a stale book.

2. **Diagnose network path:**
   ```bash
   # Check packet loss on multicast feed interface.
   netstat -s | grep -i error
   ip -s link show <FEED_INTERFACE>
   ```

3. **Check venue status page** for known outages.

4. **Restart the UDP receiver** (if process-level issue):
   ```bash
   # The kernel is a separate process from the strategy engine.
   # Restart safely — kill switch is already active.
   sudo systemctl restart kronos-md-receiver
   ```

5. **Wait for clean feed:** Allow 60 seconds of gap-free reception before
   clearing the kill switch.

6. **Clear kill switch** only after:
   - [ ] Zero sequence gaps for 60 consecutive seconds
   - [ ] Order book snapshot verified against reference (exchange web interface)
   - [ ] FE + QE sign-off (see RB-001)

---

## Root Cause Categories

| Cause | Indicator | Resolution |
|---|---|---|
| Network packet loss | `tcpdump` shows gaps | Check NIC / switch QoS |
| Process falling behind | CPU/memory spike on receiver | Scale compute or reduce load |
| Multicast routing issue | Only one venue affected | Check multicast routing table |
| Venue outage | Exchange status page | Wait for recovery, use backup feed |
| Clock jump / NTP issue | Timestamps non-monotonic | Check `chronyc tracking` |

---

## Impact Assessment

After recovery, assess whether any fills occurred during the gap window:

```sql
-- TimescaleDB: check fills in gap window
SELECT order_id, fill_price, fill_qty, fill_ns
FROM order_fills
WHERE fill_ns BETWEEN :gap_start_ns AND :gap_end_ns;
```

If fills occurred during a stale-book window, report to risk officer for review.

---

## Related Runbooks

- RB-001: Kill switch — activate during CRITICAL gap events
- RB-004: Fill divergence — may co-occur with stale book scenarios
