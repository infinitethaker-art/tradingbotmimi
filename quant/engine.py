"""Signals, target weights and the single accounting engine.

The backtest and the forward paper record both advance through ``Book.step``, so a
live-period result can never come from different arithmetic than the research.

Timing: a decision uses closes up to and including day t. It is filled at the close
of day t+1 and first earns the return of day t+2.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from quant import spec
from quant.data import Market


def rebalance_days(index: pd.DatetimeIndex, frequency: str,
                   next_session: pd.Timestamp | None = None) -> pd.DatetimeIndex:
    """Last session of each completed period.

    Whether the final date closes its period is only knowable from the exchange
    calendar, so it counts only when the caller supplies the next session.
    """
    code = {"monthly": "M", "weekly": "W-FRI"}[frequency]
    if next_session is not None:
        index = index.append(pd.DatetimeIndex([next_session]))
    periods = index.to_period(code)
    return index[:-1][periods[:-1] != periods[1:]]


def trend_score(market: Market, signal: str) -> pd.DataFrame:
    """Share of trend rules that are positive for each asset, between 0 and 1."""
    prices = market.prices
    if signal == "always_on":
        return pd.DataFrame(1.0, index=prices.index, columns=prices.columns)
    if signal == "sma_10m":
        average = prices.rolling(spec.SMA_WINDOW).mean()
        return (prices > average).astype(float).where(average.notna())
    cash_index = (1 + market.cash).cumprod()
    votes = []
    for lookback in spec.LOOKBACKS[signal]:
        excess = prices.pct_change(lookback, fill_method=None).sub(
            cash_index.pct_change(lookback, fill_method=None), axis=0)
        votes.append((excess > 0).astype(float).where(excess.notna()))
    return sum(votes) / len(votes)


def base_weights(market: Market, sizing: str) -> pd.DataFrame:
    """Fully invested weights before the trend score is applied."""
    volatility = market.returns.rolling(spec.VOL_WINDOW).std()
    if sizing == "equal":
        return pd.DataFrame(1 / len(spec.TICKERS), index=volatility.index,
                            columns=volatility.columns).where(volatility.notna())
    if sizing == "inverse_vol":
        inverse = 1 / volatility
        return inverse.div(inverse.sum(axis=1, skipna=False), axis=0)
    raise ValueError(f"Unknown sizing: {sizing}")


def target_weights(market: Market, strategy: spec.Strategy) -> pd.DataFrame:
    """Daily target weights. Weight not held in an ETF sits in T-bills."""
    return base_weights(market, strategy.sizing) * trend_score(market, strategy.signal)


@dataclass
class Book:
    """Portfolio state: NAV and drifted weights, with orders waiting for the next close."""

    weights: np.ndarray
    nav: float = 1.0
    pending: np.ndarray | None = None

    def step(self, returns: np.ndarray, cash: float, cost_bps: float) -> dict[str, float]:
        """Earn one session on held weights, then fill any pending order at the close."""
        if self.weights.sum() > 1 + 1e-9 or (self.weights < -1e-12).any():
            raise ValueError("Long-only, unlevered weights required")
        gross = float(self.weights @ returns + (1 - self.weights.sum()) * cash)
        self.weights = self.weights * (1 + returns) / (1 + gross)
        turnover = cost = 0.0
        if self.pending is not None:
            turnover = float(np.abs(self.pending - self.weights).sum())
            cost = turnover * cost_bps / 1e4
            self.weights, self.pending = self.pending.copy(), None
        net = (1 + gross) * (1 - cost) - 1
        self.nav *= 1 + net
        return {"net": net, "gross": gross, "turnover": turnover, "cost": cost}


@dataclass
class Result:
    daily: pd.DataFrame
    weights: pd.DataFrame = field(repr=False)

    @property
    def net(self) -> pd.Series:
        return self.daily["net"]

    @property
    def excess(self) -> pd.Series:
        return self.daily["net"] - self.daily["cash"]


def first_decision(market: Market) -> pd.Timestamp:
    """First month end with a full 252-session history, shared by every strategy."""
    return next(d for d in rebalance_days(market.prices.index, "monthly")
                if d >= market.prices.index[max(spec.LOOKBACKS["tsmom_12m"])])


def simulate(market: Market, targets: pd.DataFrame, frequency: str,
             cost_bps: float = spec.COST_BPS) -> Result:
    index = market.prices.index
    start = first_decision(market)
    decisions = {d for d in rebalance_days(index, frequency) if d >= start}
    returns = market.returns.to_numpy()
    cash = market.cash.to_numpy()
    wanted = targets.reindex(columns=list(spec.TICKERS)).to_numpy()
    book = Book(np.zeros(len(spec.TICKERS)))
    rows, held, dates = [], [], []
    for i in range(index.get_loc(start), len(index)):
        if index[i] != start:
            row = book.step(returns[i], cash[i], cost_bps)
            rows.append({**row, "cash": cash[i], "exposure": book.weights.sum()})
            held.append(book.weights)
            dates.append(index[i])
        if index[i] in decisions:
            if not np.isfinite(wanted[i]).all():
                raise ValueError(f"Undefined target weights on {index[i].date()}")
            book.pending = wanted[i]
    daily = pd.DataFrame(rows, index=pd.DatetimeIndex(dates))
    return Result(daily, pd.DataFrame(held, index=daily.index, columns=list(spec.TICKERS)))


def run(market: Market, strategy: spec.Strategy, cost_bps: float = spec.COST_BPS) -> Result:
    return simulate(market, target_weights(market, strategy), strategy.rebalance, cost_bps)


def run_benchmark(market: Market, weights: dict[str, float],
                  cost_bps: float = spec.COST_BPS) -> Result:
    row = [weights.get(t, 0.0) for t in spec.TICKERS]
    targets = pd.DataFrame([row] * len(market.prices), index=market.prices.index,
                           columns=list(spec.TICKERS))
    return simulate(market, targets, "monthly", cost_bps)
