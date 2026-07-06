# Exit-Logic Study — does a better exit lift breakeven above the spread? — 2026-06-20

**Author:** agent (research). **No config change.** Script: `research/backtest/exit_logic_study.py`.
**Setup:** entry held fixed at deployed (MACD-hist crossup, RSI 35–70, rel-vol ≥1.1); only the EXIT
varies. SPY + QQQ, 15-min IEX, 13 mo, walk-forward OOS (3-mo warmup, 12 folds). Realistic cost ref =
2 bps/side. **Key metric = breakeven bps/side** (slippage at which the variant nets zero); live SPY/QQQ
spread ≈ 1–2 bps, so we want breakeven comfortably **above** that.

## Results

**SPY**
| Exit variant | N | Win% | Gross 13mo | **Breakeven bps** | Net@2bp | Sharpe@2bp | MaxDD |
|--------------|---|------|-----------|-------------------|---------|-----------|-------|
| baseline SL2/TP4/macd | 78 | 47.4 | +3.78% | 2.40 | +0.59% | 0.029 | −1.57% |
| **TP0.5 SL2/TP0.5/macd** | 78 | 48.7 | **+4.98%** | **3.13** | **+1.75%** | **0.084** | −1.57% |
| TP0.75 | 78 | 47.4 | +3.83% | 2.43 | +0.64% | 0.032 | −1.57% |
| trail1.0 | 73 | 52.1 | +1.59% | 1.11 | −1.33% | −0.051 | −2.38% |
| tightSL1 | 78 | 47.4 | +3.76% | 2.38 | +0.57% | 0.028 | −1.57% |

**QQQ**
| Exit variant | N | Win% | Gross 13mo | **Breakeven bps** | Net@2bp | Sharpe@2bp | MaxDD |
|--------------|---|------|-----------|-------------------|---------|-----------|-------|
| baseline SL2/TP4/macd | 69 | 49.3 | +3.48% | 2.53 | +0.67% | 0.025 | −2.44% |
| **trail1.0 SL2/trail1.0** | 60 | 56.7 | **+4.46%** | **3.69** | **+1.98%** | **0.076** | −1.62% |
| TP0.5 | 69 | 50.7 | +3.86% | 2.78 | +1.04% | 0.043 | −2.14% |
| combo TP1.5/trail1.0 | 60 | 56.7 | +4.16% | 3.44 | +1.69% | 0.068 | −1.62% |
| trail0.5 | 64 | 48.4 | +2.68% | 2.09 | +0.09% | 0.006 | −2.25% |

## Findings

1. **The +4% TP is confirmed as the leak.** It never fires on index ETFs, so the baseline gives back
   intraday drift to the time-exit. Replacing it with a *faster* exit roughly **doubles cost headroom**:
   - **SPY** → a tight **TP +0.5%** (fires often, banks the small drift): breakeven **2.40 → 3.13 bps**,
     net@2bp **+0.59% → +1.75%**, Sharpe **0.029 → 0.084**, same maxDD.
   - **QQQ** → a **1.0% trailing stop** (locks drift, cuts give-back): breakeven **2.53 → 3.69 bps**,
     net@2bp **+0.67% → +1.98%**, Sharpe **0.025 → 0.076**, maxDD **−2.44% → −1.62%**.
2. **For the first time there's real margin over the spread** (3.1–3.7 bps breakeven vs ~1–2 bps live).
3. **Direction is robust; the exact knob is not.** Best-for-SPY ≠ best-for-QQQ, and these are the best of
   9 variants chosen post-hoc on ~60–78 trades / 12 folds — selection bias + small sample. The *mechanism*
   (cut the +4% TP; capture the small ETF drift fast) is well-founded; the specific 0.5%/1.0% values are not
   yet trustworthy enough to deploy.
4. **Still a low-edge strategy even improved.** Best Sharpe ≈ 0.08, net 13mo ≈ +1.8–2.0%. Better, not
   proven — a 2-week window remains noise-dominated. Live **market** time-exit slippage may still erode it.

## Recommendation (research only — no config.py change)

The hypothesis held: better exits materially improve cost headroom (≈2×). This is the most promising
lever found. But before any promotion:
1. **Walk-forward that re-selects the exit per fold** (not best-of-9 post-hoc) to test stability.
2. **Re-run the random-entry skill test on the winning exits** — confirm skill survives the exit change.
3. **Combine with the entry-selectivity test (#2)** — MACD-hist magnitude + higher rel-vol floors; better
   entries × better exits may compound the edge above noise.
4. Consider modelling a **limit** time-exit (lower cost) vs the current market exit.

Do **not** go live on this yet. Cross-refs: 2026-06-20_costed_backtest_and_06-09_forensic.md,
2026-06-20_go_live_readiness_assessment.md. Raw: research/backtest/exit_logic_results.json.
