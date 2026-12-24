# Does trend following beat just holding the portfolio?

A pre-registered test of a published trend rule on ten ETFs, from 2007 to 2026, after costs. The rules, hypotheses and pass marks were [committed](docs/PROTOCOL.md) before the first run, and every variant is reported.

**Not reliably.** The rule cut the worst loss from 20.0% to 10.6%, partly by carrying less risk: the same portfolio diluted with cash to equal volatility lost 12.6%. Since the rule was published in 2012 its Sharpe ratio is 0.39, against 0.34 for the same portfolio without it. The 95% interval for the gap runs from −0.26 to 0.38.

![Drawdown of the trend rule against the same portfolio without it](docs/drawdown.svg)

| 2007 to 2026, after costs | Return a year | Volatility | Sharpe | Worst loss |
|---|---|---|---|---|
| Trend rule | 4.4% | 4.3% | 0.64 | −10.6% |
| Same portfolio, no rule | 4.9% | 6.9% | 0.50 | −20.0% |
| Same portfolio, cut to equal risk | 3.7% | 4.3% | 0.50 | −12.6% |
| 60/40 | 8.1% | 11.0% | 0.62 | −32.2% |
| S&P 500 | 10.7% | 19.6% | 0.54 | −55.2% |

Two of the six tests passed, and one of those the control passes too. For the full write-up with charts, open `docs/index.html` in a browser.

## How it guards against fooling itself

- **A real control.** Same assets, weights and trading days, with only the signal removed.
- **No look-ahead.** Decisions use one close and fill at the next. A test rewrites all later prices and checks that earlier results do not move.
- **Corrections for trying things.** Deflated Sharpe ratio, probability of backtest overfitting over 12,870 splits, Hansen's SPA test and a paired stationary bootstrap.
- **Checked against published numbers.** The Sharpe statistics reproduce ten worked examples from Bailey and López de Prado.
- **Checked against other software.** Daily returns before costs match `bt`, the SPA test agrees with `arch`, and the regression errors match `statsmodels` (`scripts/crosscheck.py`).
- **Two price vendors.** They were compared day by day. Each had a dividend error, described in the protocol.
- **A forward record.** Each new decision goes into a hash-chained ledger before its fill price exists, or is marked late. Simulated money, no broker orders.

## Run it

Python 3.12 or later. The study needs no API key.

```bash
pip install -r requirements-dev.txt
python -m quant study     # download data and reproduce results/study.json
python -m quant report    # rebuild docs/index.html
python -m quant verify    # check the forward ledger
pytest -n auto
```

`python -m quant forward` extends the paper record. It needs a free Alpaca key for market data (see `.env.example`).

## Layout

| Path | Contents |
|---|---|
| `quant/` | Specification, data checks, engine, statistics, forward record and report |
| `docs/` | [Protocol](docs/PROTOCOL.md), report and [post-mortem](docs/POSTMORTEM.md) |
| `results/`, `forward/` | Saved study results and the paper ledger |
| `scheduler/`, `tools/`, `research/`, `journal/`, `incidents/` | Version one, a retired intraday bot |

Version one traded SPY and QQQ intraday on MACD, RSI and volume. It lost money after costs and is retired. The [post-mortem](docs/POSTMORTEM.md) covers why.

## Data and disclaimer

Prices come from Yahoo Finance and Alpaca, bill rates from the US Treasury and factors from the Kenneth French library. Raw data is not redistributed here, and each source has its own terms. Results are simulated. Research and education only, not investment advice.

MIT licence. Built by Meet Thaker.
