"""Check the engine and statistics against independent libraries.

These are not project dependencies. In a separate environment:
    pip install -r requirements.txt arch statsmodels bt
    python scripts/crosscheck.py
"""
import sys
from pathlib import Path

import bt
import numpy as np
import pandas as pd
import statsmodels.api as sm
from arch.bootstrap import SPA

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quant import data, engine, spec, stats  # noqa: E402

market = data.load("yahoo", end=pd.Timestamp(spec.SAMPLE_END))
index = market.prices.index
assets = market.prices.assign(CASH=(1 + market.cash).cumprod() * 100)
start = engine.first_decision(market)
decisions = [d for d in engine.rebalance_days(index, "monthly") if d >= start]
fills = [index[index.get_loc(d) + 1] for d in decisions]

for strategy in (spec.PRIMARY, spec.CONTROL):
    weights = engine.target_weights(market, strategy).loc[decisions]
    weights = weights.assign(CASH=1 - weights.sum(axis=1)).set_axis(fills)
    rules = bt.Strategy("s", [bt.algos.RunOnDate(*fills), bt.algos.WeighTarget(weights), bt.algos.Rebalance()])
    test = bt.Backtest(rules, assets.loc[fills[0]:], integer_positions=False, commissions=lambda q, p: 0.0)
    theirs = bt.run(test).prices["s"].reindex(index).loc[fills[0]:].pct_change().dropna()
    ours = engine.run(market, strategy, cost_bps=0).net.loc[theirs.index]
    gap = (theirs - ours).abs().max() * 1e4
    print(f"bt, {strategy.name}: largest daily gap {gap:.6f} bps")
    assert gap < 1e-4

control = engine.run(market, spec.CONTROL).excess
trials = pd.DataFrame({s.name: engine.run(market, s).excess for s in spec.VARIANTS})
spa = SPA(-(control / control.std()).to_numpy(), -(trials / trials.std()).to_numpy(),
          block_size=spec.BOOTSTRAP_MEAN_BLOCK, reps=3000, bootstrap="stationary", seed=1)
spa.compute()
ours = stats.superior_ability(trials, control, samples=3000)["p_value"]
print(f"arch SPA p-value {spa.pvalues['consistent']:.3f}, ours {ours:.3f}")
assert abs(spa.pvalues["consistent"] - ours) < 0.05

rng = np.random.default_rng(0)
x = pd.DataFrame(rng.normal(size=(240, 3)), columns=list("abc"))
y = 0.1 + x["a"] + rng.normal(size=240)
fit = sm.OLS(y, sm.add_constant(x)).fit(cov_type="HAC", cov_kwds={"maxlags": 4, "use_correction": True})
ours = np.array(list(stats.regress(y, x, lags=4)["t"].values()))
print(f"statsmodels: largest t-statistic gap {np.abs(ours - fit.tvalues).max():.1e}")
assert np.allclose(ours, fit.tvalues)
