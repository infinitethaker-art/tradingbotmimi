import numpy as np
import pandas as pd
import pytest

from quant import spec, stats


def series(values, start="2010-01-04"):
    return pd.Series(np.asarray(values, float), pd.bdate_range(start, periods=len(values)))


@pytest.mark.parametrize("trials, skew, kurt, expected", [
    (100, -3, 10, 0.9004), (46, -3, 10, 0.9505), (88, 0, 3, 0.9505)])
def test_deflated_sharpe_reproduces_the_published_examples(trials, skew, kurt, expected):
    """Bailey & Lopez de Prado (2014): five years of daily returns, annual Sharpe 2.5."""
    hurdle = stats.expected_max_sharpe(0.5 / 250, trials)
    value = stats.probabilistic_sharpe(2.5 / 250**0.5, hurdle, 1250, skew, kurt)
    assert value == pytest.approx(expected, abs=1e-3)


@pytest.mark.parametrize("n, skew, kurt, expected", [
    (24, 0, 3, 0.982), (24, -2.448, 10.164, 0.913), (36, -2.448, 10.164, 0.953)])
def test_probabilistic_sharpe_reproduces_the_published_examples(n, skew, kurt, expected):
    """Bailey & Lopez de Prado (2012): monthly Sharpe 0.458."""
    assert stats.probabilistic_sharpe(0.458, 0, n, skew, kurt) == pytest.approx(expected, abs=2e-3)


@pytest.mark.parametrize("periods, skew, kurt, years", [
    (250, 0, 3, 2.73), (52, 0, 3, 2.83), (12, 0, 3, 3.24), (12, -0.72, 5.78, 4.99)])
def test_track_record_length_reproduces_the_published_examples(periods, skew, kurt, years):
    """Bailey & Lopez de Prado (2012): annual Sharpe 2 against a benchmark of 1."""
    n = stats.min_track_record_days(2 / periods**0.5, skew, kurt, 1 / periods**0.5)
    assert n / periods == pytest.approx(years, abs=0.01)


def test_superior_ability_finds_a_real_winner_and_ignores_noise():
    rng = np.random.default_rng(12)
    control = series(rng.normal(0.0003, 0.01, 1500))
    trials = pd.DataFrame({k: control + rng.normal(0, 0.004, 1500) for k in range(8)})
    assert stats.superior_ability(trials, control, samples=1000)["p_value"] > 0.10
    trials[3] += 0.0006
    found = stats.superior_ability(trials, control, samples=1000)
    assert found["p_value"] < 0.01 and found["best"] == "3"


def test_expected_max_matches_simulation():
    draws = np.random.default_rng(0).normal(size=(20_000, 20)).max(axis=1).mean()
    assert stats.expected_max_sharpe(1.0, 20) == pytest.approx(draws, abs=0.05)


def test_min_track_record_is_the_inverse_of_the_probabilistic_sharpe():
    n = stats.min_track_record_days(0.05, -0.5, 6)
    assert stats.probabilistic_sharpe(0.05, 0, n, -0.5, 6) == pytest.approx(0.95)
    assert stats.min_track_record_days(-0.01, 0, 3) == float("inf")


def test_drawdown_counts_the_first_loss():
    assert stats.drawdown(series([-0.02])).min() == pytest.approx(-0.02)
    assert stats.drawdown(series([0.1, -0.5, 0.2])).min() == pytest.approx(-0.5)


def test_summary_by_hand():
    net = series([0.01, -0.01] * 126)
    result = stats.summary(net, net * 0, net * 0 + 0.01)
    assert result["cagr"] == pytest.approx((1.01 * 0.99) ** 126 - 1)
    assert result["annual_turnover"] == pytest.approx(2.52)
    assert result["sharpe"] == pytest.approx(0.0, abs=1e-12)


def test_bootstrap_blocks_have_the_requested_mean_length():
    index = stats.stationary_bootstrap(2000, 50, 21, np.random.default_rng(3))
    breaks = (np.diff(index, axis=1) % 2000 != 1).mean()
    assert 1 / breaks == pytest.approx(21, rel=0.05)
    assert index.min() >= 0 and index.max() < 2000


def test_bootstrap_separates_skill_from_noise():
    rng = np.random.default_rng(5)
    noise = series(rng.normal(0, 0.01, 2500))
    skill = noise + 0.0012
    assert stats.bootstrap_sharpe(skill, samples=1000).low > 0
    dull = stats.bootstrap_sharpe(noise - noise.mean(), samples=1000)
    assert dull.low < 0 < dull.high
    paired = stats.bootstrap_sharpe(skill, noise, samples=1000)
    assert paired.p_value < 0.01


def test_false_positive_rate_of_the_paired_test_is_near_nominal():
    rng = np.random.default_rng(11)
    hits = 0
    for trial in range(60):
        base = rng.normal(0, 0.01, 1000)
        a, b = (series(base + rng.normal(0, 0.004, 1000)) for _ in range(2))
        hits += stats.bootstrap_sharpe(a, b, samples=500, seed=trial).p_value < 0.05
    assert hits <= 8  # P(more than 8 | 5% rate) is below 1%


def test_overfitting_probability_on_noise_and_on_real_skill():
    rng = np.random.default_rng(7)
    noise = pd.DataFrame(rng.normal(0, 0.01, (1600, 20)))
    skilled = noise.copy()
    skilled[4] += 0.003
    assert stats.overfitting_probability(skilled, 10)["pbo"] == 0.0
    result = stats.overfitting_probability(noise, 10)
    assert result["splits"] == 252 and result["pbo"] > 0.25
    assert result["winner_in_sample"] > result["winner_out_of_sample"]


def test_walk_forward_only_uses_earlier_years():
    index = pd.bdate_range("2010-01-01", "2015-12-31")
    rng = np.random.default_rng(1)
    trials = pd.DataFrame(rng.normal(0, 0.01, (len(index), 2)), index, ["early", "late"])
    trials.loc[trials.index.year < 2014, "early"] += 0.005
    trials.loc[trials.index.year == 2014, "late"] += 0.05
    returns, chosen = stats.walk_forward(trials)
    assert chosen[2013] == chosen[2014] == "early"
    assert returns.index[0].year == 2013


def test_regression_recovers_known_coefficients():
    rng = np.random.default_rng(8)
    x = pd.DataFrame(rng.normal(size=(5000, 2)), columns=["a", "b"])
    y = 0.5 + 2 * x["a"] - x["b"] + rng.normal(0, 0.1, 5000)
    fit = stats.regress(y, x)
    assert list(fit["beta"].values()) == pytest.approx([0.5, 2, -1], abs=0.01)
    assert fit["r2"] > 0.99
    plain = stats.regress(y, x, lags=0)
    residual = y - 0.5 - 2 * x["a"] + x["b"]
    assert fit["t"]["alpha"] == pytest.approx(0.5 / (residual.std() / 5000**0.5), rel=0.05)
    assert plain["t"]["a"] == pytest.approx(fit["t"]["a"], rel=0.05)
