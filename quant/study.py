"""Run the pre-registered study and write ``results/study.json`` plus chart data."""
from __future__ import annotations

import json
import subprocess
from math import sqrt
from pathlib import Path

import numpy as np
import pandas as pd

from quant import data, engine, spec, stats

RESULTS = data.ROOT / "results"


def _code_version() -> str:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=data.ROOT, capture_output=True, text=True).stdout.strip()
    changed = git("status", "--porcelain", "--", "quant")
    return git("rev-parse", "--short", "HEAD") + ("+uncommitted" if changed else "")


def _interval(value: stats.Interval) -> dict[str, float]:
    return {"estimate": value.estimate, "low": value.low, "high": value.high,
            "p_value": value.p_value}


def _describe(result: engine.Result) -> dict:
    full, late = result.daily, result.daily.loc[spec.POST_PUBLICATION_START:]
    return {"full": stats.summary(full["net"], full["cash"], full["turnover"]),
            "post_publication": stats.summary(late["net"], late["cash"], late["turnover"]),
            "average_exposure": float(full["exposure"].mean())}


def match_risk(control: engine.Result, primary: engine.Result) -> engine.Result:
    """The control diluted with T-bills to the primary's volatility (protocol amendment 1)."""
    share = float(primary.net.std() / control.net.std())
    daily = control.daily.copy()
    daily["net"] = share * control.net + (1 - share) * daily["cash"]
    daily[["turnover", "cost", "exposure"]] *= share
    return engine.Result(daily, control.weights * share)


def worst_fall(named: dict[str, engine.Result]) -> dict:
    """Every portfolio over the control's own worst fall, so all rows cover one episode."""
    fall = stats.drawdown(named["control"].net)
    trough = fall.idxmin()
    peak = fall.loc[:trough][fall.loc[:trough] == 0].index[-1]
    held = {k: v.net.loc[peak:trough].iloc[1:] for k, v in named.items()}
    returns = {k: float((1 + v).prod() - 1) for k, v in held.items()}
    share = (returns["matched"] - returns["control"]) / (returns["primary"] - returns["control"])
    return {"peak": str(peak.date()), "trough": str(trough.date()), "returns": returns,
            "share_from_lower_risk": share}


def attribution(primary: engine.Result, market: data.Market, factors: pd.DataFrame) -> dict:
    """What is left after passive exposure to assets, then to equity style factors?"""
    y = stats.monthly(primary.net) - stats.monthly(primary.daily["cash"])
    assets = market.returns.loc[primary.net.index, ["SPY", "IEF", "GLD", "DBC"]]
    passive = assets.apply(stats.monthly).sub(stats.monthly(primary.daily["cash"]), axis=0)
    style = factors.drop(columns="RF")
    shared = y.index.intersection(style.index)[1:]  # the first month is partial
    return {"passive_assets": stats.regress(y.iloc[1:], passive.iloc[1:]),
            "french_factors": stats.regress(y[shared], style.loc[shared]),
            "french_last_month": str(shared[-1])}


def verdicts(r: dict) -> dict[str, bool]:
    tests = r["tests"]
    return {
        "H1": tests["primary_sharpe_post"]["low"] > 0,
        "H2": tests["versus_control_post"]["low"] > 0,
        "H3": r["strategies"]["primary"]["full"]["max_drawdown"]
              >= 0.75 * r["strategies"]["control"]["full"]["max_drawdown"],
        "H4": tests["deflated_sharpe"]["probability"] >= 0.95,
        "H5": tests["overfitting"]["pbo"] < 0.5,
        "H6": tests["superior_ability"]["p_value"] < 0.05,
    }


def compute(market: data.Market, factors: pd.DataFrame) -> tuple[dict, dict[str, pd.DataFrame]]:
    primary, control = engine.run(market, spec.PRIMARY), engine.run(market, spec.CONTROL)
    named = {"primary": primary, "control": control, "matched": match_risk(control, primary),
             **{k: engine.run_benchmark(market, w) for k, w in spec.BENCHMARKS.items()}}
    variants = {s.name: engine.run(market, s) for s in spec.VARIANTS}
    trials = pd.DataFrame({k: v.excess for k, v in variants.items()})
    per_day = trials.mean() / trials.std(ddof=1)
    late = slice(spec.POST_PUBLICATION_START, None)
    selected, choices = stats.walk_forward(trials)
    same_days = selected.index
    skew, kurt = stats.moments(primary.excess)

    results = {
        "sample": {"first": str(primary.net.index[0].date()), "last": str(primary.net.index[-1].date()),
                   "sessions": len(primary.net), "input_sha256": market.sha256,
                   "code": _code_version(), "data_notes": market.notes},
        "strategies": {k: _describe(v) for k, v in named.items()},
        "variants": {k: _describe(v) for k, v in variants.items()},
        "tests": {
            "primary_sharpe_full": _interval(stats.bootstrap_sharpe(primary.excess)),
            "primary_sharpe_post": _interval(stats.bootstrap_sharpe(primary.excess.loc[late])),
            "versus_control_full": _interval(stats.bootstrap_sharpe(primary.excess, control.excess)),
            "versus_control_post": _interval(
                stats.bootstrap_sharpe(primary.excess.loc[late], control.excess.loc[late])),
            "versus_60_40_post": _interval(
                stats.bootstrap_sharpe(primary.excess.loc[late], named["60/40"].excess.loc[late])),
            "t_statistic": stats.sharpe(primary.excess, annualise=False) * sqrt(len(primary.excess)),
            "deflated_sharpe": stats.deflated_sharpe(primary.excess, per_day.to_numpy()),
            "overfitting": stats.overfitting_probability(trials),
            "superior_ability": stats.superior_ability(trials, control.excess),
            "control_deflated_sharpe": stats.deflated_sharpe(
                control.excess, per_day.to_numpy())["probability"],
            "min_track_record_years_post": stats.min_track_record_days(
                stats.sharpe(primary.excess.loc[late], annualise=False),
                *stats.moments(primary.excess.loc[late])) / spec.TRADING_DAYS,
            "min_track_record_years": stats.min_track_record_days(
                stats.sharpe(primary.excess, annualise=False), skew, kurt) / spec.TRADING_DAYS,
        },
        "walk_forward": {"sharpe": stats.sharpe(selected),
                         "primary_same_days": stats.sharpe(primary.excess.loc[same_days]),
                         "control_same_days": stats.sharpe(control.excess.loc[same_days]),
                         "choices": {str(k): v for k, v in choices.items()}},
        "costs": {f"{bps:g}": {
            "primary": stats.sharpe(engine.run(market, spec.PRIMARY, bps).excess),
            "control": stats.sharpe(engine.run(market, spec.CONTROL, bps).excess)}
            for bps in spec.COST_GRID_BPS},
        "stress": {name: {k: float((1 + v.net.loc[a:b]).prod() - 1) for k, v in named.items()}
                   for name, (a, b) in spec.STRESS_WINDOWS.items()},
        "control_worst_fall": worst_fall(named),
        "variant_correlation": float(trials.corr().to_numpy()[np.triu_indices(len(variants), 1)].mean()),
        "attribution": attribution(primary, market, factors),
    }
    results["verdicts"] = verdicts(results)
    curves = pd.DataFrame({k: (1 + v.net).cumprod() for k, v in named.items()})
    falls = pd.DataFrame({k: stats.drawdown(v.net) for k, v in named.items()})
    return results, {"wealth": curves, "drawdown": falls, "weights": primary.weights}


def cross_check(first: data.Market, second: data.Market) -> dict:
    """Repeat primary and control on another vendor's prices over the shared dates."""
    end = min(first.prices.index[-1], second.prices.index[-1])
    begin = second.prices.index[0]
    out = {}
    for name, market in (("yahoo", first), ("alpaca", second)):
        prices = market.prices.loc[begin:end]
        clipped = data.Market(prices, market.cash.loc[prices.index], market.sha256)
        p, c = engine.run(clipped, spec.PRIMARY), engine.run(clipped, spec.CONTROL)
        out[name] = {"primary": stats.sharpe(p.excess), "control": stats.sharpe(c.excess),
                     "primary_cagr": stats.summary(p.net, p.daily["cash"])["cagr"],
                     "first": str(p.net.index[0].date()), "last": str(p.net.index[-1].date())}
    return out


def monthly_curves(curves: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Month-end wealth and the worst drawdown inside each month: enough to draw, no raw data."""
    month = curves["wealth"].index.to_period("M")
    return curves["wealth"].groupby(month).last().add_prefix("wealth:").join(
        curves["drawdown"].groupby(month).min().add_prefix("drawdown:")).rename_axis("month")


def write(results: dict, curves: dict[str, pd.DataFrame], folder: Path = RESULTS) -> None:
    folder.mkdir(exist_ok=True)
    (folder / "study.json").write_text(json.dumps(results, indent=1, sort_keys=True) + "\n",
                                       encoding="utf-8", newline="\n")
    monthly_curves(curves).round(6).to_csv(folder / "curves.csv", lineterminator="\n")
