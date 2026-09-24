# TJR liquidity-sweep strategy for the trading bot

Source: https://youtu.be/9Bdwg_XfFV8

Video: “Teaching My Friend How To Day Trade” — TJR, 2026-08-29, 1:05:13.

## Summary
The video teaches a discretionary NASDAQ reversal framework: wait for a significant H1/H4 high or low to be swept, drop to 15m/5m, require a close-based break of structure, wait for a retrace and continuation close, then target opposing liquidity while avoiding the first 10–20 minutes after the market opens.

## Verdict
**Park it as a bounded research experiment. Do not teach it to the deployed bot or trade it yet.** Build a falsifiable backtest specification first; only continue if the out-of-sample, cost-adjusted results beat random controls.

## What is actually in this video
- Core sequence: H1/H4 liquidity sweep → 15m/5m close-based break of structure → retrace → continuation close → opposing-liquidity target.
- It briefly explains fair-value gaps as possible retrace areas.
- It does not teach order blocks, breaker blocks, Fibonacci 79%, Asia/London session-liquidity rules, or 1-minute confirmation. Those belong to other TJR material.
- It gives no objective stop-loss rule, position-sizing rule, minimum reward/risk threshold, or definition of a “significant” high/low. “Hesitation,” “clean break,” and “let the chart whisper” are discretionary judgments.

## Profitability evidence
- The video itself contains only a few hand-selected/replay examples: two winning demonstrations, one losing demonstration, one skipped CPI day, and hindsight illustrations. This is not performance evidence.
- A 2026 Stockholm University bachelor’s thesis operationalised a broader related TJR framework on NVDA from 2025-01-02 to 2026-03-12. Backtest: +18.39%, 275 trades, 43.64% wins, 9.37% maximum equity drawdown, profit factor 1.18.
- Its live-chart forward check was negative: −0.05%, six trades, profit factor 0.68. It was too small to prove or disprove the backtest.
- The thesis is not a test of this exact video: it imported additional rules including inverse FVG, Fibonacci 79%, order blocks and breaker blocks. It tested one asset and one historical period, reported no clear commission model, and sometimes held positions for up to 47h44 despite an intraday design.

## Fit with Meet’s current bot
- Reusable for research: NYSE calendar, walk-forward backtest pattern, cost scoring, random-entry controls and reporting conventions.
- Current production mismatch: 15-minute IEX data, long-only signals, fixed-notional sizing and fixed percentage stops/targets. The video’s framework needs 5m/15m triggers, H1/H4 levels, shorts, structural targets and an invented-but-explicit stop rule.
- Alpaca supports 4-hour historical bars, so “H4 is unavailable” is false; the current data wrapper simply only constructs minute-based requests.
- Alpaca Basic can query historical SIP data when the requested end time is at least 15 minutes old, so a $99/month live SIP plan is not required for the initial historical backtest. Real-time deployment would be a separate data decision.
- A separate Alpaca account is unnecessary for research/backtesting. It becomes advisable if a second paper bot runs concurrently because the current reconciler treats all broker positions as belonging to the existing bot.

## Minimum honest experiment
1. Define significant H1/H4 swing levels mechanically.
2. Fix one open filter, e.g. no entries before 09:50 ET.
3. Define a sweep threshold and close-based BOS exactly.
4. Define retrace and continuation-close rules.
5. Add an explicit structural stop and opposing-liquidity target.
6. Test NQ/QQQ-equivalent data with commissions, spread and slippage.
7. Use walk-forward/out-of-sample folds and a same-time random-entry control.
8. Reject it unless it remains positive after costs across multiple regimes and beats the control.
