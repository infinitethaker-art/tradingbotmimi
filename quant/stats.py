"""Performance measurement and the tests that decide whether to believe it.

Sharpe ratios are computed on returns in excess of T-bills. Functions that take a
Sharpe ratio document whether it is annualised; mixing the two is a common error.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from math import e, sqrt
from statistics import NormalDist

import numpy as np
import pandas as pd

from quant import spec

NORMAL = NormalDist()
EULER_GAMMA = 0.5772156649015329


def sharpe(excess: np.ndarray | pd.Series, annualise: bool = True) -> float:
    values = np.asarray(excess, dtype=float)
    deviation = values.std(ddof=1)
    if len(values) < 2 or deviation == 0:
        return float("nan")
    return float(values.mean() / deviation * (sqrt(spec.TRADING_DAYS) if annualise else 1))


def drawdown(net: pd.Series) -> pd.Series:
    """Decline from the running peak, counting starting capital as the first peak."""
    wealth = (1 + net).cumprod()
    return wealth / wealth.cummax().clip(lower=1.0) - 1


def summary(net: pd.Series, cash: pd.Series, turnover: pd.Series | None = None) -> dict[str, float]:
    years = len(net) / spec.TRADING_DAYS
    excess = net - cash
    fall = drawdown(net)
    growth = float((1 + net).prod() ** (1 / years) - 1)
    downside = float(np.sqrt((excess.clip(upper=0) ** 2).mean()) * sqrt(spec.TRADING_DAYS))
    under = (fall < 0).astype(int)
    longest = int(under.groupby((under == 0).cumsum()).sum().max())
    result = {
        "cagr": growth,
        "volatility": float(net.std(ddof=1) * sqrt(spec.TRADING_DAYS)),
        "sharpe": sharpe(excess),
        "sortino": float(excess.mean() * spec.TRADING_DAYS / downside) if downside else float("nan"),
        "max_drawdown": float(fall.min()),
        "calmar": growth / abs(float(fall.min())) if fall.min() < 0 else float("nan"),
        "longest_drawdown_days": longest,
        "skew": moments(net)[0],
        "kurtosis": moments(net)[1],
        "worst_month": float(monthly(net).min()),
    }
    if turnover is not None:
        result["annual_turnover"] = float(turnover.sum() / years)
    return result


def monthly(returns: pd.Series) -> pd.Series:
    return (1 + returns).groupby(returns.index.to_period("M")).prod() - 1


def moments(values: pd.Series | np.ndarray) -> tuple[float, float]:
    """Skewness and non-excess kurtosis (3 for a normal distribution)."""
    x = np.asarray(values, dtype=float)
    z = (x - x.mean()) / x.std()
    return float((z**3).mean()), float((z**4).mean())


def probabilistic_sharpe(sr: float, benchmark: float, n: int, skew: float, kurt: float) -> float:
    """P(true Sharpe > benchmark), Bailey & Lopez de Prado (2012). Per-period Sharpes."""
    spread = sqrt(1 - skew * sr + (kurt - 1) / 4 * sr**2)
    return NORMAL.cdf((sr - benchmark) * sqrt(n - 1) / spread)


def expected_max_sharpe(variance: float, trials: float) -> float:
    """Best Sharpe expected from ``trials`` skill-less strategies. Same units as sqrt(variance)."""
    if trials <= 1:
        return 0.0
    return sqrt(variance) * ((1 - EULER_GAMMA) * NORMAL.inv_cdf(1 - 1 / trials)
                             + EULER_GAMMA * NORMAL.inv_cdf(1 - 1 / (trials * e)))


def deflated_sharpe(excess: pd.Series, trial_sharpes: np.ndarray) -> dict[str, float]:
    """PSR against the best Sharpe luck alone would give, Bailey & Lopez de Prado (2014)."""
    sr = sharpe(excess, annualise=False)
    hurdle = expected_max_sharpe(float(np.var(trial_sharpes, ddof=1)), len(trial_sharpes))
    skew, kurt = moments(excess)
    return {"probability": probabilistic_sharpe(sr, hurdle, len(excess), skew, kurt),
            "hurdle_annual": hurdle * sqrt(spec.TRADING_DAYS), "trials": len(trial_sharpes)}


def min_track_record_days(sr: float, skew: float, kurt: float, benchmark: float = 0.0,
                          confidence: float = 0.95) -> float:
    """Observations needed before ``sr`` (per period) is distinguishable from ``benchmark``."""
    if sr <= benchmark:
        return float("inf")
    spread = 1 - skew * sr + (kurt - 1) / 4 * sr**2
    return 1 + spread * (NORMAL.inv_cdf(confidence) / (sr - benchmark)) ** 2


def stationary_bootstrap(n: int, samples: int, mean_block: float,
                         rng: np.random.Generator) -> np.ndarray:
    """Index matrix (samples x n) with geometric block lengths, Politis & Romano (1994)."""
    index = np.empty((samples, n), dtype=np.int32)
    index[:, 0] = rng.integers(n, size=samples)
    restart = rng.random((samples, n)) < 1 / mean_block
    fresh = rng.integers(n, size=(samples, n))
    for t in range(1, n):
        index[:, t] = np.where(restart[:, t], fresh[:, t], (index[:, t - 1] + 1) % n)
    return index


@dataclass(frozen=True)
class Interval:
    estimate: float
    low: float
    high: float
    p_value: float  # one-sided, H0: the quantity is <= 0


def bootstrap_sharpe(excess: pd.Series, versus: pd.Series | None = None,
                     samples: int = spec.BOOTSTRAP_SAMPLES,
                     mean_block: float = spec.BOOTSTRAP_MEAN_BLOCK,
                     seed: int = spec.SEED) -> Interval:
    """95% interval for a Sharpe ratio, or for a paired difference of two."""
    data = [np.asarray(excess, dtype=float)]
    if versus is not None:
        if not excess.index.equals(versus.index):
            raise ValueError("Paired comparison needs identical dates")
        data.append(np.asarray(versus, dtype=float))
    rng = np.random.default_rng(seed)
    draws = []
    for _ in range(0, samples, 500):
        index = stationary_bootstrap(len(data[0]), 500, mean_block, rng)
        parts = [x[index].mean(axis=1) / x[index].std(axis=1, ddof=1) for x in data]
        draws.append(parts[0] - parts[1] if versus is not None else parts[0])
    simulated = np.concatenate(draws)[:samples] * sqrt(spec.TRADING_DAYS)
    estimate = sharpe(data[0]) - (sharpe(data[1]) if versus is not None else 0.0)
    low, high = np.quantile(simulated, [0.025, 0.975])
    # Centre on the estimate so the resamples obey the null, then ask how often luck beats it.
    p_value = (1 + np.sum(simulated - estimate >= estimate)) / (samples + 1)
    return Interval(estimate, float(low), float(high), float(p_value))


def overfitting_probability(trials: pd.DataFrame, blocks: int = spec.CSCV_BLOCKS) -> dict:
    """Probability of backtest overfitting via CSCV, Bailey, Borwein, Lopez de Prado & Zhu.

    How often the in-sample winner lands in the bottom half out of sample, over
    every way of splitting the blocks in two.
    """
    if blocks % 2:
        raise ValueError("CSCV needs an even number of blocks")
    values = trials.to_numpy()[: len(trials) // blocks * blocks]
    chunks = values.reshape(blocks, -1, values.shape[1])
    size = chunks.shape[1] * blocks // 2
    total, squares = chunks.sum(axis=1), (chunks**2).sum(axis=1)

    def block_sharpe(chosen: tuple[int, ...]) -> np.ndarray:
        mean = total[list(chosen)].sum(axis=0) / size
        variance = squares[list(chosen)].sum(axis=0) / size - mean**2
        return mean / np.sqrt(variance)

    logits, slope = [], []
    everything = set(range(blocks))
    for chosen in combinations(range(blocks), blocks // 2):
        inside = block_sharpe(chosen)
        outside = block_sharpe(tuple(everything - set(chosen)))
        winner = int(inside.argmax())
        rank = float((outside < outside[winner]).sum() + 1) / (values.shape[1] + 1)
        logits.append(np.log(rank / (1 - rank)))
        slope.append((inside[winner], outside[winner]))
    pairs = np.array(slope) * sqrt(spec.TRADING_DAYS)
    return {"pbo": float(np.mean(np.array(logits) <= 0)), "splits": len(logits),
            "winner_in_sample": float(np.median(pairs[:, 0])),
            "winner_out_of_sample": float(np.median(pairs[:, 1]))}


def superior_ability(trials: pd.DataFrame, control: pd.Series,
                     samples: int = spec.BOOTSTRAP_SAMPLES,
                     mean_block: float = spec.BOOTSTRAP_MEAN_BLOCK,
                     seed: int = spec.SEED) -> dict[str, float | str]:
    """Hansen (2005) SPA test, consistent version: does ANY variant beat the control?

    Every series is first scaled to the same volatility, so a higher mean is a higher
    Sharpe ratio and a variant cannot win merely by holding more risk.
    """
    edge = trials.div(trials.std(ddof=1)).sub(control / control.std(ddof=1), axis=0).to_numpy()
    n = len(edge)
    mean = edge.mean(axis=0)
    rng = np.random.default_rng(seed)
    resampled = np.concatenate([
        np.stack([edge[row].mean(axis=0) for row in stationary_bootstrap(n, 250, mean_block, rng)])
        for _ in range(0, samples, 250)])
    error = resampled.std(axis=0, ddof=1)
    recentre = np.where(mean / error > -sqrt(2 * np.log(np.log(n))), mean, 0.0)
    luck = np.maximum(((resampled - recentre) / error).max(axis=1), 0)
    observed = max(float((mean / error).max()), 0.0)
    return {"statistic": observed, "p_value": float((luck >= observed).mean()),
            "best": str(trials.columns[int((mean / error).argmax())])}


def walk_forward(trials: pd.DataFrame, minimum_years: int = 3) -> tuple[pd.Series, dict[int, str]]:
    """Each year, hold whichever variant had the best Sharpe on all earlier data."""
    pieces, chosen = [], {}
    first = trials.index[0] + pd.DateOffset(years=minimum_years)
    for year in range(first.year + (first.day_of_year > 1), trials.index[-1].year + 1):
        history = trials[trials.index.year < year]
        winner = str((history.mean() / history.std(ddof=1)).idxmax())
        chosen[year] = winner
        pieces.append(trials.loc[trials.index.year == year, winner])
    return pd.concat(pieces), chosen


def regress(y: pd.Series, x: pd.DataFrame, lags: int | None = None) -> dict:
    """OLS with Newey-West standard errors. The intercept is alpha per period."""
    design = np.column_stack([np.ones(len(x)), x.to_numpy(dtype=float)])
    target = y.to_numpy(dtype=float)
    n, k = design.shape
    lags = int(4 * (n / 100) ** (2 / 9)) if lags is None else lags
    inverse = np.linalg.inv(design.T @ design)
    beta = inverse @ design.T @ target
    residual = target - design @ beta
    scores = design * residual[:, None]
    meat = scores.T @ scores
    for lag in range(1, lags + 1):
        cross = scores[lag:].T @ scores[:-lag]
        meat += (1 - lag / (lags + 1)) * (cross + cross.T)
    error = np.sqrt(np.diag(inverse @ meat @ inverse) * n / (n - k))
    names = ["alpha", *x.columns]
    return {"beta": dict(zip(names, beta.tolist(), strict=True)),
            "t": dict(zip(names, (beta / error).tolist(), strict=True)),
            "r2": float(1 - residual @ residual / ((target - target.mean()) @ (target - target.mean()))),
            "n": n, "lags": lags}
