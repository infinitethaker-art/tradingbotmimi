import numpy as np
import pandas as pd
import pytest

from quant import engine, spec
from quant.data import Market


def make_market(days=900, seed=1, returns=None, cash=0.0001):
    index = pd.bdate_range("2010-01-04", periods=days)
    rng = np.random.default_rng(seed)
    if returns is None:
        returns = rng.normal(0.0003, 0.01, (days, len(spec.TICKERS)))
    prices = 100 * (1 + pd.DataFrame(returns, index, list(spec.TICKERS))).cumprod()
    return Market(prices, pd.Series(cash, index, name="cash"), "test")


@pytest.fixture(scope="module")
def market():
    return make_market()


def test_changing_the_future_never_changes_the_past(market):
    """The look-ahead test: rewrite everything after a date and compare what came before."""
    cut = 700
    changed = market.prices.copy()
    noise = np.random.default_rng(9).normal(0, 0.05, changed.iloc[cut:].shape)
    changed.iloc[cut:] = changed.iloc[cut - 1].to_numpy() * np.cumprod(1 + noise, axis=0)
    altered = Market(changed, market.cash, "altered")
    for strategy in (*spec.VARIANTS, spec.CONTROL):
        before = engine.run(market, strategy).daily
        after = engine.run(altered, strategy).daily
        last_safe = market.prices.index[cut - 1]
        pd.testing.assert_frame_equal(before.loc[:last_safe], after.loc[:last_safe])
        assert not before.equals(after)


def test_decision_is_filled_one_session_later_and_earns_the_session_after():
    days = 300
    returns = np.zeros((days, len(spec.TICKERS)))
    market = make_market(returns=returns, days=days, cash=0.0)
    start = market.prices.index.get_loc(engine.first_decision(market))
    returns[start + 1, 0] = 0.10  # the fill session: too late to earn
    returns[start + 2, 0] = 0.05  # the first session actually held
    market = make_market(returns=returns, days=days, cash=0.0)
    net = engine.run_benchmark(market, {"SPY": 1.0}, cost_bps=0).net
    assert net.iloc[0] == pytest.approx(0.0)
    assert net.iloc[1] == pytest.approx(0.05)


def test_book_accounting_by_hand():
    book = engine.Book(np.array([0.5, 0.25]), nav=100.0, pending=np.array([0.2, 0.2]))
    row = book.step(np.array([0.10, -0.04]), cash=0.01, cost_bps=10)
    gross = 0.5 * 0.10 + 0.25 * -0.04 + 0.25 * 0.01
    turnover = abs(0.2 - 0.55 / (1 + gross)) + abs(0.2 - 0.24 / (1 + gross))
    assert row["gross"] == pytest.approx(gross)
    assert row["turnover"] == pytest.approx(turnover)
    assert book.nav == pytest.approx(100 * (1 + gross) * (1 - turnover * 0.001))
    assert book.pending is None


def test_book_rejects_leverage_and_shorts():
    for weights in ([0.7, 0.5], [-0.1, 0.5]):
        with pytest.raises(ValueError, match="unlevered"):
            engine.Book(np.array(weights)).step(np.zeros(2), 0.0, 5)


def test_buy_and_hold_matches_the_price_series(market):
    result = engine.run_benchmark(market, {"SPY": 1.0}, cost_bps=0)
    prices = market.prices["SPY"]
    held = result.net.iloc[1:]
    expected = prices.iloc[-1] / prices[result.net.index[0]] - 1
    assert (1 + held).prod() - 1 == pytest.approx(expected)


def test_costs_only_reduce_returns_and_scale_with_turnover(market):
    free = engine.run(market, spec.PRIMARY, cost_bps=0).daily
    paid = engine.run(market, spec.PRIMARY, cost_bps=20).daily
    traded = paid["turnover"] > 0
    assert (paid.loc[traded, "net"] < free.loc[traded, "net"]).all()
    assert np.allclose(paid.loc[~traded, "net"], free.loc[~traded, "net"])
    assert np.allclose(paid["cost"], paid["turnover"] * 0.002)


def test_weights_are_long_only_unlevered_and_ordered_by_volatility(market):
    for strategy in spec.VARIANTS:
        weights = engine.target_weights(market, strategy).dropna()
        assert (weights >= 0).all().all()
        assert (weights.sum(axis=1) <= 1 + 1e-9).all()
    base = engine.base_weights(market, "inverse_vol").dropna()
    volatility = market.returns.rolling(spec.VOL_WINDOW).std().loc[base.index]
    assert (base.idxmax(axis=1) == volatility.idxmin(axis=1)).all()


def test_steady_trends_are_held_or_avoided():
    returns = np.tile(np.linspace(-0.002, 0.002, len(spec.TICKERS)), (600, 1))
    returns = returns + np.random.default_rng(2).normal(0, 1e-5, returns.shape)
    market = make_market(days=600, returns=returns, cash=0.0)
    for signal in spec.SIGNALS:
        score = engine.trend_score(market, signal).iloc[-1]
        assert (score.iloc[:5] == 0).all() and (score.iloc[5:] == 1).all()


def test_period_end_needs_the_calendar_for_the_final_date():
    index = pd.DatetimeIndex(["2026-01-29", "2026-01-30", "2026-02-02", "2026-02-27"])
    assert list(engine.rebalance_days(index, "monthly")) == [pd.Timestamp("2026-01-30")]
    known = engine.rebalance_days(index, "monthly", pd.Timestamp("2026-03-02"))
    assert known[-1] == pd.Timestamp("2026-02-27")
    same_month = engine.rebalance_days(index[:1], "monthly", pd.Timestamp("2026-01-30"))
    assert len(same_month) == 0


def test_all_strategies_share_one_evaluation_window(market):
    windows = {engine.run(market, s).daily.index[0] for s in (*spec.VARIANTS, spec.CONTROL)}
    windows.add(engine.run_benchmark(market, {"SPY": 0.6, "IEF": 0.4}).daily.index[0])
    assert len(windows) == 1
