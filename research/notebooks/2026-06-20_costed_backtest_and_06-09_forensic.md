# Costed Backtest + 06-09 Forensic + "Why isn't the start profitable?" — 2026-06-20

**Author:** agent (research layer). **No config change.** ISOLATION: research/ never imported by tools/.
**Feed:** IEX. **Window:** 2025-04-30 → 2026-06-18 (13 mo), walk-forward OOS (3-mo warmup, 12 monthly folds).
**Deployed params modelled:** MACD 12/26/9, RSI 35–70, rel-vol ≥1.1, stop −2%, TP +4%, time-exit 15:30 ET
(`TRADE_END_OFFSET_MIN=30`), $1600 notional, SPY+QQQ. Scripts: `cost_sensitivity_study.py`,
`cost_universe_study.py` (re-run 2026-06-20).

---

## 1. Does the signal have edge? — yes, but wafer-thin and cost-fragile

**SPY, 78 OOS trades, win rate 47.4%, gross avg trade +0.048%:**

| Cost/side | Net total ret (13mo) | Sharpe/trade | Win% | MaxDD |
|-----------|---------------------|--------------|------|-------|
| 0 bps | +3.78% | 0.177 | 47.4 | −1.37% |
| 1 bps | +2.17% | 0.103 | 46.2 | −1.47% |
| **2 bps** | **+0.59%** | **0.029** | 44.9 | −1.57% |
| 5 bps | −4.01% | −0.192 | 38.5 | −4.32% |

**Breakeven slippage = 2.4 bps/side.** Above that the edge is negative.

**Random-entry skill test** (500 sims, same one-position structure, same SL/TP/time-exit, 2 bps/side):
random mean −2.12% (p10 −5.48 / p50 −2.12 / p90 +1.26); **strategy +0.59% → beats 84% of random draws.**
→ The entry signal has **genuine, non-random skill.** But strategy (+0.59%) sits *below* random's p90
(+1.26%): it beats most random draws, not all — the skill is small.

**QQQ** (cost_universe_study): gross +3.48% / Sharpe 0.119; net @live spread 1.76 bps = +2.23% / Sharpe
0.078. **VIABLE but barely.** (AAPL/NVDA/TSLA dead-or-marginal at live spread — correctly already dropped.)

**Context:** Buy-and-hold SPY over the same OOS window = **+21.41%** (full exposure vs the strategy's brief
intraday exposure — not a like-for-like, but the strategy's +3.78% gross is a lot of machinery for little).

## 2. Why isn't the start profitable? — net-of-cost expectancy ≈ 0

Four compounding reasons:

1. **The edge barely clears costs.** Gross avg trade +0.048%; breakeven 2.4 bps/side. SPY/QQQ spreads run
   ~1–2 bps in liquid hours, so live the strategy operates **right on its breakeven line.** Paper shows
   `slippage +0.0000%` on every exit (idealized) — live **market** time-exits at 15:30 will pay real
   spread+slippage, pushing net expectancy **negative.**
2. **Exit asymmetry caps the winners.** TP is +4% — on SPY/QQQ that almost never fires intraday (live: 0
   TP hits in the whole window). Winners are capped at "whatever drift survives to the 15:30 time-exit,"
   while losers take the **full −2% stop.** Result: win rate <50% with small wins vs full-size losses.
3. **Marginal entries dilute the edge.** Live examples: 06-17 SPY entered at MACD-hist **0.071** (≈0
   momentum); 06-18 SPY at **rel-vol 1.20x** (barely over the 1.1 floor). These low-conviction signals
   are exactly the ones near the random-entry boundary.
4. **At Sharpe ~0.03–0.18, 2 weeks is pure noise.** Live 06-04→06-18 = **−$76.90 (−0.077%)** is fully
   inside the noise band of a ~zero-edge process. It neither confirms nor denies edge — that's the point.

## 3. 06-09 forensic (the −$61.37 day): two morning stop-outs in a reversal

| Trade | Entry (ET) | Entry px | Exit (ET) | Cause | PnL |
|-------|-----------|----------|-----------|-------|-----|
| SPY | 09:45 | $745.31 | 11:55 | **−2% STOP** ($730.44) | −$29.62 |
| QQQ #1 | 09:54 | $723.50 | 10:48 | **−2% STOP** ($709.07) | −$28.78 |
| QQQ #2 (re-entry) | 15:00 | $706.47 | 15:30 | time-exit | −$2.97 |

Both morning MACD-crossup entries fired then reversed straight through their −2% stops within 1–2h
(−$58 of the −$61). The day was a trend-up open that rolled over — the worst regime for a momentum-
crossup long. Findings:
- **Stops DO fire** (kills the old "−2% stop never triggers on SPY" assumption — it does on reversal days).
- **Same-day re-entry is structurally allowed:** QQQ stopped at 10:48, re-entered 15:00. The re-entry
  guard only blocks *while open*; once flat, a fresh signal re-enters the same name same day. **No
  one-trade-per-symbol-per-day cap exists** in config.py. Low damage this time (−$2.97), but it adds
  variance with no demonstrated edge.

## 4. Recommendations (research only — no config.py change without approval)

**Verdict: do NOT go live.** The realistic-cost backtest says net expectancy ≈ 0 (breakeven 2.4 bps/side;
live market time-exits likely exceed it). The signal has skill but isn't monetizable *as currently exited
and sized*. Waiting out the 90-day gate would mostly just confirm noise. Attack the leaks first:

1. **Fix the exit asymmetry (highest leverage).** Backtest a trailing stop and/or a realistic TP that
   actually fires (e.g. +0.5–1%), and a **limit** time-exit vs the current market exit. The capped-win /
   full-loss shape + market-exit cost is where the thin edge bleeds out.
2. **Raise entry selectivity.** Test a MACD-hist magnitude floor and a higher rel-vol floor; measure the
   effect on per-trade edge and **breakeven bps** (goal: breakeven materially above live spread, not on it).
3. **Add a one-trade-per-symbol-per-day cap** and re-measure (06-09 re-entry motivates it).
4. **Keep paper running** for reliability, but treat profitability as a research problem to solve *before*
   the gate — not something the gate will fix on its own.

See also: research/notebooks/2026-06-20_go_live_readiness_assessment.md, journal/trade_journal.md.
Raw results: research/backtest/cost_sensitivity_results.json, cost_universe_results.json.
