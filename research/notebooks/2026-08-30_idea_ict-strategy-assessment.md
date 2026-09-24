# ICT strategy assessment

## Summary
Inner Circle Trading (ICT), developed by Michael Huddleston, is a discretionary price-action framework combining market structure, liquidity pools and sweeps, order blocks, fair-value gaps, kill zones, retracements and intermarket confirmation. Even a broker-authored overview explicitly describes ICT as discretionary rather than mechanical.[2]

## Verdict
**Kill ICT as a wholesale replacement for the current bot. Park selected primitives as research hypotheses.**

## What appears real
- Stop-loss and take-profit orders can cluster around obvious levels. New York Fed research found clustering around round numbers and evidence that support/resistance levels can predict some intraday interruptions, although results varied by currency and firm.[3][4]
- Intraday market activity is time-dependent, so session filters are economically plausible.[2]
- Failed breakouts, trend continuation, pullbacks and short-term liquidity reversals are legitimate hypotheses to test.[unverified]

## What is not established
- OHLC candles cannot prove that a selected candle is an institutional “order block” or that institutions intentionally engineered a stop hunt.[unverified]
- A three-candle fair-value gap is not the same thing as a gap in the live limit order book.[unverified]
- The exact OTE Fibonacci zone, named kill zones, Silver Bullet and stacked-confluence story lack independently replicated evidence as a package.[unverified]
- ICT’s flexibility allows both reversal and continuation narratives after the fact, creating high hindsight and overfitting risk.[2]

## Evidence
A commercial but detailed seven-year NQ study reported that order blocks, FVGs, liquidity sweeps and the Silver Bullet failed or were statistically insignificant after costs; only pullback continuation worked, and non-ICT retracement depths performed better than the advertised Fibonacci zone.[5] This is suggestive rather than definitive because the code and complete rules were not published.[unverified]

A Stockholm University bachelor’s thesis operationalised a broader TJR/ICT-adjacent framework on NVDA and produced a profitable historical backtest, but the authors warned against generalisation; its six-trade forward check was negative.[8]

The wider base rate is harsh: a major day-trader study found that fewer than 1% predictably earned positive abnormal returns after fees.[7]

## Fit with Meet’s bot
The current MACD bot is not an appropriate host for “all of ICT.”[unverified] Its 15-minute IEX data, long-only execution, fixed-notional sizing and fixed percentage stops conflict with multi-timeframe structural levels, shorts and structural stops.[unverified] Reusable pieces are the walk-forward harness, cost modelling, calendar, random-entry controls and reporting discipline.[unverified]

The only defensible experiment is to test one primitive at a time on appropriate data: prior-day high/low sweep and reclaim; 5-minute displacement/FVG continuation; or a time-filtered trend pullback. Pre-register every rule, include costs, use conservative intrabar fills, compare with random and generic technical baselines, and require untouched out-of-sample success.

## Sources

[2] https://fxopen.com/blog/en/what-are-the-inner-circle-trading-concepts
    > "The ICT methodology is not a mechanical strategy. It relies on discretionary analysis rather than fixed rules."
[3] https://www.newyorkfed.org/research/epr/00v06n2/0007osle.html
    > "The author offers strong evidence that the levels help to predict intraday trend interruptions. However, the levels' predictive power is found to vary across the exchange rates and firms examined."
[4] https://www.newyorkfed.org/medialibrary/media/research/staff_reports/sr125.pdf
    > "The requested execution rates of these orders are strongly clustered at round numbers, which are often used as support and resistance levels."
[5] https://tick-stream.xyz/blog/does-ict-work-backtest-order-blocks-fvg-ote
    > "four of the five core setups fail, and the one that “works” has nothing to do with the Fibonacci levels ICT is famous for."
[7] https://papers.ssrn.com/sol3/papers.cfm?abstract_id=529063
    > "However, less than 1% of the total population of day traders is able to predictably and reliably earn positive abnormal returns net of fees."
[8] https://su.diva-portal.org/smash/get/diva2:2064818/FULLTEXT01.pdf
    > "The backtest therefore indicates that the implemented version of the TJR frame- work was profitable on the tested NVIDIA sample, but the result should be interpreted with caution."
