# Go-Live Readiness Assessment — 2026-06-20

**Author:** agent (research/reporting layer). **Status:** for user review. Does NOT modify `config.py`.
**Data sources:** Telegram session reports (06-11→06-18) + **live Railway DB** (`/app/db/trades.db`,
table `positions.pnl_realized`, pulled via `railway ssh` 2026-06-20) + Railway worker logs (06-15/16).

---

## TL;DR

We are **progressing on reliability, standing still (slightly negative) on edge**. Going live on a
calendar date is **not** supported by the evidence. The 90-day paper gate effectively **restarted on
2026-06-04** when the universe was narrowed to SPY/QQQ — we have ~10 trading sessions on the real
production config, not 90 days. Recommendation: **do not go live yet; reset the gate to ≈ 2026-09-04
and make it conditional on demonstrated, cost-adjusted positive expectancy.**

---

## 1. Realized PnL on the production config (SPY/QQQ, $1600), DB-authoritative

| Date | Trades | Net PnL |
|------|--------|---------|
| 06-04 | QQQ, SPY | +$8.83 |
| 06-05 | — | flat |
| 06-08 | QQQ | −$5.63 |
| 06-09 | SPY, QQQ, QQQ | **−$61.37** |
| 06-10 | QQQ, SPY | −$36.30 |
| 06-11 | SPY, QQQ | +$35.70 |
| 06-12/15/16 | — | flat |
| 06-17 | QQQ, SPY | −$16.51 |
| 06-18 | SPY | −$1.62 |
| 06-19 | — | closed (Juneteenth) |

**Net 06-04→06-18 = −$76.90** (−0.077% on $100k). **Day-level: 1 win / 5 losses / 4 flat.**
This is statistical noise on magnitude, but the *direction* is negative and there is **zero evidence
of positive edge** on the config we would actually deploy.

## 2. Why even this number flatters the strategy

1. **Paper time-exit fills show 0.0000% slippage.** Every Telegram SELL reports `Expected = Fill,
   Slippage +0.0000%`. Paper market exits are idealized. Live SPY/QQQ end-of-session market sells
   will pay spread + slippage **every** exit → live expectancy is **worse** than this −$77.
2. **TP essentially never hits; ~all exits are time-exits.** Across the window, winners and losers
   alike closed via the end-of-session flatten, not the take-profit. The "edge" is just whatever
   intraday drift survives to the time-exit — exactly the thing real costs eat.
3. **Feed is IEX, not SIP** — partial tape; signal prices and rel-vol are on thin data.
4. The early "+$12" (06-04) that seeded optimism was actually **+$8.83**, and was one session.

## 3. Reliability — this side IS progressing

- No HALT storm since the 2026-05-29 reconciliation fixes; clean every session 06-08→06-18.
- Bot ran and scanned every trading day; the 06-03 pre-market-skip scheduler bug did **not** recur.
- WebSocket drops (06-16 ×2) self-healed and reconciled CLEAN. Telegram 429/502s are API-side.
- Currently **flat, 0 open positions**. State is clean.
- **Open reliability wart (pre-live blocker):** the `held_for_orders` time-exit race fired on
  **both** legs on 06-11; only the built-in retry saved the flatten. A non-retried failure in live =
  unhedged overnight position. Must be hardened before any live consideration.

## 4. Honest answer to "are we on track for the go-live date?"

**No — not if that date assumed a completed 90-day paper gate.** The production config is ~2 weeks
old. The gate clock restarted 2026-06-04. We also have not demonstrated edge — the necessary, not
just sufficient, condition. The repo has no committed Phase-5 checklist / written go-live date file;
that should be located or recreated so "ready" is defined by criteria, not a calendar.

## 5. Recommended next actions (no config changes)

1. **Re-run the cost-aware backtest with realistic time-exit slippage + spread** on current SPY/QQQ
   params, and reconcile against live paper. Supersede `a26e022` ("only SPY/QQQ have edge") with a
   **time-exit-aware, costed** version — live paper shows TP rarely fires, which the prior backtest
   may not have modeled.
2. **Forensic on 06-09 (−$61.37, 3 trades, same-day QQQ re-entry).** Pull `signal_events` for that
   day; evaluate a one-trade-per-symbol-per-day rule (re-entry guard only blocks while open).
3. **Harden the `held_for_orders` time-exit retry** (execution-layer change → requires user approval;
   do NOT edit `tools/execution/` without sign-off).
4. **Keep paper running** to accumulate the real-config gate. Proposed gate: ≈ 2026-09-04 **AND**
   cost-adjusted realized expectancy > 0 over the window **AND** zero unresolved reliability incidents.
5. Do **not** move the go-live date earlier. On current evidence, live expectancy looks negative.
