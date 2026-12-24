# Research protocol

Written on 24 December 2026 and committed before any strategy in it was run on real prices. The git history shows the order. Later changes are listed under Amendments; nothing above that heading is edited afterwards.

## Question

Does a published trend-following rule, applied to ten liquid US-listed ETFs after costs, add anything over holding the same diversified portfolio without the rule?

The first version of this project never asked the second half of that question. It compared an intraday signal with zero and with random entries, tuned it for months, and lost money once costs were charged.

## What is already known

- **The published effect.** [Moskowitz, Ooi and Pedersen (2012)](https://fairmodel.econ.yale.edu/ec439/jpde.pdf) report a diversified Sharpe ratio above 1 across 58 futures. [Hurst, Ooi and Pedersen (2017)](https://fairmodel.econ.yale.edu/ec439/hurst.pdf) report 0.76 net over 1880–2016, falling to 0.41 in 2010–2016.
- **The case against.** [Huang et al. (2020)](https://ideas.repec.org/a/eee/jfinec/v135y2020i3p774-794.html) find little asset-by-asset evidence for it. [Zakamulin (2018)](https://econpapers.repec.org/RePEc:bla:irvfin:v:18:y:2018:i:2:p:317-327) finds moving-average timing indistinguishable from buy and hold once look-ahead is removed.
- **Decay.** [McLean and Pontiff (2016)](https://www.gwern.net/doc/economics/2016-mclean.pdf) find stock predictors earn 58% less after publication.
- **Prior expectation.** Shallower drawdowns, a modest Sharpe ratio, and probably no statistically reliable improvement over the control. Those papers trade 58 to 67 futures long and short; this study trades ten ETFs, long only.

The data are not blind. Everyone knows roughly what markets did in 2008, 2020 and 2022. Fixing the rules in advance limits how the results can be shopped, but only the forward record is truly out of sample.

## Data

| Input | Source | Use |
|---|---|---|
| Total-return daily closes, ten ETFs | Yahoo chart endpoint | Main study, February 2006 to 30 November 2026 |
| Same, consolidated tape | Alpaca market-data API | Cross-check from 2016, and the forward record |
| 13-week Treasury bill rate | US Treasury | Return on cash and the risk-free rate |
| Five factors and momentum, monthly | Kenneth French data library | Attribution only |

The quality gate refuses missing, stale, non-positive or implausible prices and calendar holes. Raw data is not redistributed. Results carry a SHA-256 of their inputs.

The two price sources were compared before this protocol was fixed. They agree to within about 2 bps a day on average. The exceptions are the March 2020 closes, where one uses the closing auction and the other the last trade, and distributions that one vendor or the other had missing or doubled. The sample stops at 30 November 2026 because the December distributions had not settled.

## Strategy under test

Universe: SPY, EFA, EEM, VNQ, IEF, TLT, LQD, TIP, GLD, DBC. Long only, no leverage.

1. **Sizing.** Weight each ETF by the inverse of its 63-day volatility, scaled to sum to 100%.
2. **Trend score.** The share of three lookbacks (63, 126 and 252 sessions) over which the ETF beat T-bills: 0, 1/3, 2/3 or 1. Blending avoids betting on one lookback.
3. **Target.** Sizing times score. Whatever is not held in ETFs earns the T-bill rate.
4. **Timing.** Decide at the last close of the month, trade at the next session's close, start earning the session after that.
5. **Costs.** 5 bps per side on all turnover, swept over 0, 2, 5, 10 and 20.

**Control:** identical, with every trend score set to 1. **Benchmarks:** 60/40 in SPY and IEF, and SPY alone, rebalanced monthly at the same costs.

**Post-publication period:** from 1 June 2012, after the 2012 paper appeared.

## Hypotheses and pass marks

| | Claim | Passes if |
|---|---|---|
| H1 | It earned more than cash after publication | 95% bootstrap interval for the post-publication Sharpe ratio is above 0 |
| H2 | **The trend rule beats the control after publication** | 95% bootstrap interval for the paired Sharpe difference is above 0 |
| H3 | It reduced losses | Maximum drawdown at least 25% shallower than the control's, full sample |
| H4 | It survives the number of things tried | Deflated Sharpe probability of at least 0.95 across all 20 variants, full sample |
| H5 | The choice of variant is not overfit | Probability of backtest overfitting below 0.5 |
| H6 | Some variant has real timing skill | Hansen SPA p-value below 0.05 against the control, full sample |

H2 decides the headline. If H2 fails, the report says the timing rule did not demonstrably add value, whatever the other rows show.

## Every variant that will be run

Five signals (3-, 6- and 12-month trend, the blend, and a 10-month moving average), two sizings (equal, inverse volatility) and two calendars (monthly, weekly): 20 variants. All are reported. None may replace the primary strategy, however well it does.

Also reported: yearly walk-forward selection among the 20, regressions on passive asset returns and on the French factors with Newey-West errors, six stress windows fixed in `quant/spec.py`, the cost sweep, and the same study on the second data source.

Bootstrap: stationary, 5,000 resamples, mean block of 21 sessions, fixed seed.

## Known limits

- The ETFs were chosen knowing they survived and grew. That flatters every row, including the control.
- Fills at the closing price ignore market impact. Flat costs understate bad days.
- About fourteen post-publication years can detect a Sharpe difference of roughly 0.5, not 0.1.
- No tax, currency or fund-access effects, although a UK investor would face all three.

## Forward record

After the study, the primary strategy runs unchanged on new data. Each decision is written down before its fill price exists. Simulated money only, no broker orders. The record is judged after the minimum track-record length implied by the backtest, not before.

## Amendments

**1. Matched-risk control, 24 December 2026, added after seeing the results.** The rule ran at 4.3% volatility and the control at 6.9%, so H3 could pass simply because the rule held more cash. The report now also shows the control mixed with a fixed share of T-bills so that its full-sample volatility equals the rule's. The share uses hindsight, so this is a diagnostic, not a strategy. The two full-sample worst losses fall in different crashes, so the report also compares every portfolio over the control's own worst fall. No hypothesis, pass mark or verdict changed.

**2. Reading the forward record, 24 December 2026.** The "minimum track-record length" above only tests whether the rule beats cash. It is 6.7 years at the full-sample Sharpe ratio and about 18 at the post-publication one. Neither would settle H2, which would take decades at the measured gap. The record is therefore a test of process and honesty, not a verdict on H2. It opened with a one-off mid-month decision on 23 December 2026; all later decisions fall at month ends.

**3. H4 has a weaker null than intended, 24 December 2026.** It tests against cash, not against the control, and the control passes it as well. It is not evidence for the trend rule.
