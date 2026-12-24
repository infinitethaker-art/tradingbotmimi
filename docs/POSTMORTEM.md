# Post-mortem: the intraday bot, April to September 2026

Version one traded SPY and QQQ (and for a while NVDA, AAPL and TSLA) on 15-minute MACD, RSI and volume signals, in an Alpaca paper account. It is retired. No real money was ever at risk.

## Outcome

| Evidence | Result |
|---|---|
| Paper account, 4 to 18 June, SPY and QQQ | −$76.90 on $1,600 positions. One winning day after the first |
| Backtest, consolidated data, 264 SPY and 231 QQQ trades | At 2 bps a side: SPY −$157.77, QQQ −$14.64 |
| Same backtest with no costs | SPY +$11.16, QQQ +$133.22 |
| Rejected signals in that backtest | 1,793 for SPY and 1,791 for QQQ |
| Earlier SPY backtest on partial (IEX) data, random entries | 84th to 90th percentile of 500 draws, which is not significant |

The signal was close to zero before costs and negative after them. That fits the published record on short-horizon trading. Among Brazilian futures traders who persisted for more than 300 days, [97% lost money](https://ideas.repec.org/p/spa/wpaper/2019wpecon47.html).

## What went wrong

1. **The idea was never tested before it was built.** The bot was deployed in April and costs were first modelled on 29 May. That first test showed a break-even near 3 bps a side, thin enough to stop and rethink. Work carried on, and a sounder backtest in September came out negative at 2 bps.
2. **Tuning came before evidence.** Volume, RSI, MACD window, exit and symbol studies all searched overlapping data from the same year or so. The best of nine exits was then read as an improvement.
3. **The early backtests were wrong in the bot's favour.** Stops filled at prices the market never traded at, a trailing stop used highs from before entry, and drawdown ignored the first loss.
4. **The backtest and the bot were different strategies.** The live code had a second entry rule the studies did not model, and it ignored the exit signal they relied on.
5. **Weak benchmarks.** "Better than random entries" was treated as skill. In the May backtest, holding SPY returned 22.6% over the same window, against 1.4%.
6. **Position size silently blocked trades.** At $750 a trade the bot could not buy one share of SPY, its best symbol. It announced each approval and then dropped the order.
7. **It depended on paid hosting.** When the Railway trial ended, so did the bot, with its trade history still on the hosted volume.

## What went right

- **Incidents were investigated properly.** The [29 May report](../incidents/2026-05-29.md) follows a restart storm back to a double entry the day before, using broker and database records.
- **The execution layer became solid.** It has an order journal written before sending, no blind resends, fill accounting in one transaction, and reconciliation that stops trading when the books disagree.
- **It never went live.** Paper results were treated as a test of the plumbing, and the evidence was allowed to win.

## What carried over

| Lesson | In version two |
|---|---|
| Test the idea first | Rules, hypotheses and pass marks committed before the first run |
| Count every attempt | All 20 variants reported, with corrections for having tried them |
| One engine | Backtest and forward record share the same accounting code, and a test checks they agree |
| Prove there is no look-ahead | A test rewrites the future and checks that the past does not move |
| Use a benchmark that can embarrass you | A control with the same assets and no signal |
| No paid parts | Free data and free scheduled runs |

## Known defects left in place

The bot is not running, and these sit in the protected execution folder, so they are documented and not changed. Fix both before it ever runs again.

- **A broker rejection halts the bot for good.** `order_manager.py` treats an explicit 4xx refusal as an uncertain submission and waits for an order that does not exist.
- **Unfilled entry orders are never cancelled.** One that fills after the time-exit check can be held overnight, after its stop has expired.
