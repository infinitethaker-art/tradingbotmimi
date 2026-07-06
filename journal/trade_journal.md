# Trade Journal

Human-readable record of live (paper) sessions, newest first. Maintained by the
agent from the Telegram session reports. **Authoritative source of truth is the
live DB on Railway (`/app/db/trades.db`)** — this file is a convenience cache so
trade context survives across chat sessions. All sessions PAPER unless noted.

---

## 2026-06-05 → 06-18 — backfill from Telegram + live Railway DB (authoritative)

Backfilled 2026-06-20 from pasted Telegram reports **reconciled against the live DB**
(`/app/db/trades.db` via `railway ssh`, table `positions`, `pnl_realized`). The Telegram
paste was **missing the two worst sessions (06-08, 06-09)** — DB is source of truth below.
All PAPER, feed IEX, SPY/QQQ universe, $1600 notional. **Net 06-05→06-18 = −$85.73.**

---

## 2026-06-18 (Thu) — PAPER — −$1.62

**Session start:** equity $99,933.90 · SPY,QQQ · IEX. Noon ping: 0 taken / 0 rejected.

| Symbol | Qty | Entry | Exit | PnL | Notes |
|--------|-----|-------|------|-----|-------|
| SPY | 2 sh | $747.52 | $745.90 (time exit) | **−$1.62** | SIGNAL 13:00 ET; MACD hist 0.391, RSI 55.9, **rel-vol 1.20x (barely cleared filter)** |

QQQ no signal. Single small losing time-exit. Net −$1.62 (DB).

---

## 2026-06-17 (Wed) — PAPER — −$16.51

**Session start:** equity $99,966.94 · SPY,QQQ · IEX.

| Symbol | Qty | Entry | Exit | PnL | Notes |
|--------|-----|-------|------|-----|-------|
| QQQ | 2 sh | $735.01 | ~$725.73 (time exit) | **−$9.28** | SIGNAL 09:30 ET; MACD 0.719, RSI 54.4, rel-vol 1.66x |
| SPY | 2 sh | $749.16 | ~$741.92 (time exit) | **−$7.23** | SIGNAL 13:45 ET; **MACD hist 0.071 (near-zero momentum)**, RSI 52.9, rel-vol 1.40x |

Both losers, both time-exit (neither stop nor TP). Net −$16.51 (DB). Weak entries — SPY's MACD hist 0.071 is barely positive.

---

## 2026-06-12 (Fri), 06-15 (Mon), 06-16 (Tue) — PAPER — NO TRADES (flat)

3 sessions, equity held **$99,966.94** throughout. Bot ran and scanned (~18 scans/session); **0 signals taken, 0 rejected** each day. Railway logs confirm genuine `NO_SIGNAL` (RSI HIGH/LOW or VOL filter blocked entries) — **not** a scheduler/sleep failure. WebSocket reconnected twice on 06-16 (self-healed, reconciled CLEAN). Some Telegram getUpdates 429/502/timeout on 06-16 AM (API-side, transient). No incidents.

---

## 2026-06-11 (Thu) — PAPER — +$35.70 (only green day in window)

**Session start:** equity $99,921.81 · SPY,QQQ · IEX. Noon ping: 2 taken / 2 rejected.

| Symbol | Qty | Entry | Exit | PnL | Notes |
|--------|-----|-------|------|-----|-------|
| QQQ | 2 sh | $702.73 | $715.85 (time exit) | **+$26.25** | SIGNAL 09:45 ET; MACD 0.840, RSI 58.8, rel-vol 1.89x |
| SPY | 2 sh | $729.70 | ~$739.18 (time exit) | **+$9.45** | SIGNAL 09:45 ET; MACD 0.353, RSI 54.0, rel-vol 1.99x |

Both winners, both **time-exit (TP at $730.87/$758.90 never hit)** — gains are intraday drift, not TP captures. Net +$35.70 (DB).

**⚠️ `held_for_orders` time-exit race recurred on BOTH legs.** QQQ and SPY each threw `insufficient qty available (requested 2, available 0), held_for_orders: 2` on the first market-sell attempt (bracket TP/SL legs reserving the shares); the built-in retry recovered both. Known transient — **but it fired on every position today.** In live, a flatten that fails and does *not* retry = unhedged overnight position. Treat as a pre-live blocker.

---

## 2026-06-10 (Wed) — PAPER — −$36.30

**Session start:** equity ~$99,958 · SPY,QQQ · IEX. Noon ping: 2 taken / 1 rejected.

| Symbol | Qty | Entry | Exit | PnL | Notes |
|--------|-----|-------|------|-----|-------|
| QQQ | 2 sh | $706.88 | ~$693 (**STOP-LOSS**, stop=$693.01) | **−$13.88** | stop actually fired |
| SPY | 2 sh | $737.21 | $726.00 (time exit) | **−$22.42** | time-exit well below entry |

Both losers; QQQ hit its hard stop. Net −$36.30 (DB). This is the session shown as "block 1" in the Telegram paste.

---

## 2026-06-09 (Tue) — PAPER — −$61.37 ← WORST SESSION (not in Telegram paste)

**3 trades: SPY, QQQ, QQQ (QQQ re-entered same day).** Net **−$61.37** (DB). Per-symbol breakdown not yet pulled. **Flag:** a same-day QQQ re-entry after a closed position — the re-entry guard only blocks while a position is *open*, so it allows re-entering a symbol later the same day. Losing on both QQQ entries the same session is a possible leak (candidate rule: one-trade-per-symbol-per-day). **Action: pull this day's `signal_events` to see what re-triggered QQQ.**

---

## 2026-06-08 (Mon) — PAPER — −$5.63 (not in Telegram paste)

1 trade, QQQ. Net −$5.63 (DB). Small losing session.

---

## 2026-06-05 (Fri) — PAPER — NO TRADES (flat)

No closed positions in DB; no signals taken. Equity unchanged.

---

## 2026-06-04 (Thu) — PAPER — first session on new config (SPY,QQQ / $1600)

**Session start:** equity $100,035.42 · **Symbols: SPY, QQQ** ✓ (narrowed universe live) · feed IEX.

**Trades:**
| Symbol | Qty | Entry | Exit | PnL | Notes |
|--------|-----|-------|------|-----|-------|
| QQQ | 2 sh | $739.77 | ~$743.22 (time exit; 2nd sell fill not in paste) | ≈ **+$6.90** | RSI 50.5, rel-vol 1.54x |
| SPY | 2 sh | $755.54 | $758.24 (time exit) | **+$5.40** | RSI 59.1; **first SPY trade ever** |

**Net = +$8.83** (DB-confirmed 2026-06-20; the live ≈+$12 estimate overstated it — QQQ 2nd fill now reconciled). Both viable symbols traded, both small winners.

**✅ Config fix validated.** SPY finally trades: `int(1600/755) = 2 shares` (was qty 0 at $750 → never traded). Universe is SPY,QQQ only. Side benefit confirmed: alert spam dropped (1 midday ping, not 5×). Single session = noise, but the bot is now trading the *right* symbols and can actually fill them.

---

## 2026-06-03 (Wed) — PAPER — NO SESSION (bot slept through)

Daily report: **0 scans / 0 signals / 0 trades / $0.** The bot did not run Wednesday's session.

**Root cause — pre-market-restart scheduler bug (NOT the config).** The config change (`WATCHLIST=SPY,QQQ`, notional `1600`) was applied pre-market (~09:00 ET), triggering redeploy(s). bot.log shows 3 restarts at 12:58–13:06 UTC (08:58–09:06 ET), each logging `Next session 2026-06-04 09:30 ET — sleeping 24.5h`. The process restarted **before** the 09:30 open; the outer loop in [main.py `__main__`](../scheduler/main.py) only runs `main()` when `open ≤ now < close`, and `_next_market_open()` always counts from **tomorrow** — so a restart in the pre-market window (00:00–09:30 ET) on a trading day skips *today* and sleeps to *tomorrow*. Bot woke Thursday, skipped Wednesday.

Config verified fine live (`SPY,QQQ` / `1600`). **Fix needed:** `_next_market_open()` should return *today's* open when `now < today's open` on a trading day. **Until fixed, any pre-market redeploy skips that day** — do not push/redeploy pre-market.

---

## 2026-06-02 (Tue) — PAPER

**Session start:** equity $100,033.70 (Mon ≈ +$19) · feed IEX · WATCHLIST still all 5.

**Trades:**
| Symbol | Qty | Entry | Exit | PnL | Notes |
|--------|-----|-------|------|-----|-------|
| AAPL | 2 sh | $308.97 | $314.78 (time exit) | **+$11.62** | win |
| TSLA | 1 sh | $416.58 | $420.40 (time exit) | +$3.82 | win; entered at RSI 38 (near oversold) |
| NVDA | 3 sh | $229.77 | $225.20 (**STOP-LOSS**) | **−$13.71** | hit −2% stop (~225.17) mid-morning; entered at RSI 70.0 (boundary) |

**Net ≈ +$1.73.** SPY not traded (qty 0 again). No QQQ signal. So once more, **only the single-stock names traded** — the flat-to-losing universe.

**Alert-duplication (cosmetic, NOT multiple instances) — diagnosed from bot.log.** Session-start fired 5× and the noon ping 5× with different positions (None,None,AAPL,None,TSLA). Initially suspected multiple instances — **disproven by the logs.** bot.log shows a SINGLE boot (Mon 06-01 13:30, one `Lock acquired (PID 1)`) and **no `main:` boot on 06-02** — the same process ran continuously (WS reconnect at 07:34, then the day's trades). Cause: there are **5 Loop A threads (one per watchlist symbol)**, each with its own `_session_alerted_date`/`_noon_alerted_date` ([loop_a.py:104-105](../scheduler/loop_a.py#L104-L105), [311-319](../scheduler/loop_a.py#L311-L319)). Since `main()` blocks past close, the process spans days; on a new day all 5 threads each fire the daily session-start + noon alert, and each noon ping reports ITS symbol's position (SPY/QQQ/NVDA→None, AAPL/TSLA→held — exact match). Monday showed 1 because that was the boot day (main.py sends it once). **No concurrency, no double-trade risk — purely cosmetic alert spam.** Fix (low priority): send the daily session-start/noon ping once per day, not once per symbol-thread.

**🔬 Research confirmed live — the −2% stop chops volatile single-stocks.** NVDA stopped out −$13.71 mid-morning (it's volatile enough that the stop actually fires, unlike SPY where it never does). NVDA: +$15 Mon (lucky) / −$13.71 Tue (stopped) = noise → matches the 13-month "NVDA flat/no-edge" finding. Also: NVDA entered at RSI **70.0** — the research-preferred `RSI_HIGH=65` would have *rejected* this entry and avoided the loss (one trade = noise, but directionally consistent).

---

## 2026-06-01 (Mon) — PAPER

**Session start:** equity $100,014.49 · feed IEX · AUTO_EXECUTE on · WATCHLIST still all 5 (SPY,QQQ,NVDA,AAPL,TSLA — narrowing not yet applied).

**Trades:**
| Symbol | Qty | Entry | Exit | PnL | Notes |
|--------|-----|-------|------|-----|-------|
| NVDA | 3 sh | $218.97 | $223.99 (time exit) | **+$15.06** | rel-vol 3.70x; big winner |
| AAPL | 2 sh | $307.87 | $307.38 (time exit) | −$0.98 | entered 14:30 ET |
| QQQ | 1 sh | $738.79 | time-exit submitted (fill not in paste) | ~flat | rel-vol 2.31x |
| SPY | — | — | — | — | **DROPPED — qty 0 (see finding)** |

**🚩 Finding — SPY is un-tradeable at $750 notional.** SPY signalled 3× (≈$757–759) and each was approved, but `submit_bracket_entry` computes `qty = int(750 / 757) = 0` → order skipped (returns None) every time. **The strategy's single best symbol (per backtest) literally never trades**, because `MVP_POSITION_NOTIONAL_USD=750` < 1 SPY share (~$757). QQQ barely clears (750/739 → qty 1); if QQQ rises above ~$750 it drops to 0 too. Both index ETFs (the only viable symbols per research) are at/above the notional → fragile-to-zero quantity. To actually trade them, notional must be raised (e.g. ≥ ~$1,600 for ≥2 sh) — fractional shares won't work because bracket orders require whole shares.

**Note — NVDA won today (+$15), but that's one session of noise.** The 13-month walk-forward says NVDA is flat/no-edge; one green day does not refute it. Do not read it as edge.

**Time-exit:** AAPL and QQQ both hit the `held_for_orders` first-attempt failure again (bracket legs reserve the shares); the built-in retry recovered both. NVDA exited clean. Known transient.

**Reporting caveat:** midday showed "3 taken" but one of those was an SPY signal that never became an order (qty 0). The `taken` counter likely overcounts qty-0 drops — the disposition is stamped SUBMITTED in Loop A before Loop B drops it.

---

## 2026-05-29 (Fri) — PAPER

**Session start:** equity $100,023.31 · loss limit $3,000.70 (3%) · feed IEX · AUTO_EXECUTE on.

**Incident (open):** Morning reconciliation HALT storm — broker held `{NVDA, AAPL}`
positions + orders `aeedccdf`, `25e70c74` that the DB had no record of. Bot
crash-restarted ~every 36s (Railway `restartPolicyType=ALWAYS`) re-alerting each
time. Self-recovered once the broker went flat (NVDA cleared, then AAPL), then
reconciled CLEAN and resumed. Root cause of the divergence NOT yet confirmed
(needs live DB dump). See [incidents/2026-05-29.md](../incidents/2026-05-29.md).

**Trades (both time-exited at session end):**
| Symbol | Side | Qty | Avg entry | Exit | client_order_id | Signal | Realized PnL |
|--------|------|-----|-----------|------|-----------------|--------|--------------|
| AAPL | long | 2 sh | $313.99 | $311.41 (time exit) | AAPL_20260529_ENTER_1330 | MACD 0.242, RSI 68.9, rel-vol 2.94x | −$5.16 |
| TSLA | long | 1 sh | $437.98 | $434.32 (time exit) | TSLA_20260529_ENTER_1600 | MACD 0.072, RSI 52.1, rel-vol 1.50x | −$3.66 |

**Session result (daily report):** 115 scans · 4 signals · **2 taken** · **2 rejected** · 4 fills · realized PnL **−$8.81**.
Both positions closed by time-exit; neither TP nor SL hit. Feed IEX.
(My −$8.82 estimate from rounded alert prices matched the official −$8.81 to the cent. Paper — validates plumbing, not edge.)

**Both rejections were `SYMBOL_ALREADY_OPEN`** (re-entry guard working): AAPL re-signalled
on the 14:00 bar while already held (entered 13:45); TSLA re-signalled on the 16:30 bar
while already held (entered 16:15). RSI/vol/MACD all passed both times — the strategy keeps
signalling a held symbol on consecutive bars. This is the exact pattern that, *without* the
guard, caused the 05-28 double-entry → HALT incident. Today it was correctly blocked.

**Time-exit note (AAPL):** first market-sell attempt was rejected —
`insufficient qty available (requested 2, available 0), held_for_orders: 2` — the
shares were reserved by the open bracket TP/SL legs (related order
`537a7372`). Alpaca's bracket-cancel is async; the built-in retry succeeded on a
later attempt and AAPL sold 2 @ $311.41. Transient, self-recovered. The
`⚠️ TIME EXIT FAILED` alert is misleading because it then succeeded.

**Reconciler note:** no mid-session restart occurred, so the phantom-position race
(#3) did NOT fire today. AAPL held bracket legs for the whole hold — real-world
proof that reconciler fix #1 matters: a restart mid-hold would have flagged those
legs as orphans and HALTed under the *current* (deployed) code.

Notes: live `MVP_POSITION_NOTIONAL_USD` ≈ $750 (Railway env), not the 500 in local `.env`.
