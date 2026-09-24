import datetime
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research.backtest import validation as v


def fixture_session(day="2026-09-08", close="16:00"):
    opened = pd.Timestamp(f"{day} 09:30", tz=v.ET)
    closed = pd.Timestamp(f"{day} {close}", tz=v.ET)
    schedule = pd.DataFrame({"market_open": [opened], "market_close": [closed]})
    index = pd.date_range(opened, closed, freq="15min", inclusive="left")
    bars = pd.DataFrame({"open": 100., "high": 100.2, "low": 99.8,
                         "close": 100., "volume": 1000, "symbol": "SPY",
                         "data_feed": "iex"}, index=index)
    signals = pd.DataFrame({"candidate": False, "entry": False, "exit": False,
                            "filter_reason": ""}, index=index)
    signals.loc[index[0], ["candidate", "entry"]] = True
    return bars, schedule, signals


P = v.Parameters(35, 70, 1.1)


def test_signal_bar_cannot_supply_entry_price_or_pre_entry_trailing_peak():
    bars, schedule, signals = fixture_session()
    bars.iloc[0, bars.columns.get_loc("high")] = 110
    bars.loc[bars.index[1], ["open", "high", "low", "close"]] = [101, 101.2, 100.8, 101]
    result = v.simulate(bars, schedule, v.Parameters(35, 70, 1.1, trailing_stop_pct=.01),
                        signals=signals)
    trade = result["trades"][0]
    assert trade["entry_reference"] == 101
    assert trade["entry_time"] == bars.index[1].isoformat()
    assert trade["exit_reference"] <= 101.2


def test_gap_stop_uses_observed_open_and_initial_loss_is_drawdown():
    bars, schedule, signals = fixture_session()
    bars.loc[bars.index[2], ["open", "high", "low", "close"]] = [95, 96, 94, 95]
    result = v.simulate(bars, schedule, P, v.Assumptions(cost_bps_per_side=0), signals=signals)
    assert result["trades"][0]["exit_reference"] == 95
    assert result["trades"][0]["exit_reason"] == "STOP_GAP"
    assert result["metrics"]["net_pnl_usd"] == pytest.approx(-80)
    assert result["metrics"]["max_drawdown_daily_pct"] == pytest.approx(-.08)
    assert v.drawdown_pct([98], 100) == pytest.approx(-2)


def test_ambiguous_bar_stops_before_target():
    bars, schedule, signals = fixture_session()
    bars.loc[bars.index[2], ["high", "low"]] = [105, 97]
    result = v.simulate(bars, schedule, P, signals=signals)
    assert result["trades"][0]["exit_reference"] == 98
    assert result["metrics"]["ambiguous_stop_and_target_bars"] == 1


@pytest.mark.parametrize("close,exit_time", [("16:00", "15:30"), ("13:00", "12:30")])
def test_time_exit_uses_scheduled_open_and_rejects_late_signal(close, exit_time):
    bars, schedule, signals = fixture_session(close=close)
    flatten = pd.Timestamp(f"2026-09-08 {exit_time}", tz=v.ET)
    bars.loc[flatten, ["open", "high", "low", "close"]] = [101, 103, 100, 102]
    signals.loc[flatten - pd.Timedelta(minutes=15), ["candidate", "entry"]] = True
    result = v.simulate(bars, schedule, P, signals=signals)
    assert result["trades"][0]["exit_time"] == flatten.isoformat()
    assert result["trades"][0]["exit_reference"] == 101
    assert result["metrics"]["taken_trades"] == 1
    assert result["metrics"]["rejected_signals"] == 1
    assert result["metrics"]["rejection_reasons"] == {"OUTSIDE_ENTRY_WINDOW": 1}


def test_missing_session_bars_fail_instead_of_dropping_open_positions():
    bars, schedule, signals = fixture_session()
    with pytest.raises(ValueError, match="Incomplete session"):
        v.simulate(bars.drop(bars.index[-3]), schedule, P, signals=signals)


@pytest.mark.parametrize("defect", ["mixed_feed", "mixed_symbol", "nan", "duplicate", "naive", "bad_ohlc"])
def test_invalid_data_rejected(defect):
    bars, _, _ = fixture_session()
    if defect == "mixed_feed":
        bars.iloc[0, bars.columns.get_loc("data_feed")] = "sip"
    elif defect == "mixed_symbol":
        bars.iloc[0, bars.columns.get_loc("symbol")] = "QQQ"
    elif defect == "nan":
        bars.iloc[0, 0] = np.nan
    elif defect == "duplicate":
        bars = pd.concat([bars.iloc[:1], bars])
    elif defect == "naive":
        bars.index = bars.index.tz_localize(None)
    else:
        bars.iloc[0, bars.columns.get_loc("low")] = 200
    with pytest.raises(ValueError):
        v.validate_bars(bars)


def test_costs_are_per_side_bps_and_proxy_never_claims_execution_equivalence():
    assert v.net_return(0, 2) == pytest.approx((1-.0002)/(1+.0002)-1)
    bars, schedule, signals = fixture_session()
    result = v.simulate(bars, schedule, P, signals=signals)
    assert result["production_execution_equivalence"] is False
    assert result["execution_model"] == "next_open_market_proxy"
    assert result["metrics"]["net_pnl_usd"] < 0


def test_cash_shortfall_rejects_trade_without_changing_fixed_notional():
    bars, schedule, signals = fixture_session()
    result = v.simulate(bars, schedule, P, v.Assumptions(initial_cash=500, notional_per_trade=1600),
                        signals=signals)
    assert result["assumptions"]["notional_per_trade"] == 1600
    assert result["metrics"]["taken_trades"] == 0
    assert result["metrics"]["rejection_reasons"] == {"INSUFFICIENT_CASH": 1}


def test_indicator_reimplementation_matches_runtime_rolling_windows():
    # Parity is checked in tests; neither implementation imports the other.
    from tools.features.features import compute
    index = pd.date_range("2026-01-02", periods=110, freq="15min", tz=v.ET)
    close = 100 + np.sin(np.arange(110) / 3) + np.arange(110) / 100
    bars = pd.DataFrame({"close": close, "volume": 1000 + np.arange(110) * 11,
                         "symbol": "SPY", "data_feed": "iex"}, index=index)
    calculated = v.baseline_features(bars)
    for n in (27, 49, 50, 65, 110):
        window = bars.iloc[max(0,n-50):n].reset_index(names="timestamp")
        window["timestamp"] = window["timestamp"].map(lambda t: t.isoformat())
        expected = compute(window.to_dict("records"))
        actual = calculated.iloc[n-1]
        assert actual["macd_hist"] == expected[-1]["macd_hist"]
        assert actual["prev_hist"] == expected[-2]["macd_hist"]
        assert actual["rsi"] == expected[-1]["rsi_14"]
        assert actual["relative_volume"] == expected[-1]["relative_volume"]


def test_gain_only_rsi_is_100_and_momentum_continuation_is_evaluated():
    index = pd.date_range("2026-01-02", periods=50, freq="15min", tz=v.ET)
    features = v.baseline_features(pd.DataFrame({"close": np.arange(50)+100.,
                                                "volume": 1000}, index=index))
    assert features.iloc[-1]["rsi"] == 100
    frame = pd.DataFrame({"prev_hist": [1.], "macd_hist": [1.1], "rsi": [50.],
                          "relative_volume": [1.2]})
    assert bool(v.baseline_signals(frame, P).iloc[0]["entry"])


def test_walk_forward_enforces_embargo_and_four_week_holdout():
    dates = pd.bdate_range("2026-01-02", periods=100, tz=v.ET)
    schedule = pd.DataFrame({"market_open": dates+pd.Timedelta(hours=9,minutes=30),
                             "market_close": dates+pd.Timedelta(hours=16)})
    cutoff = dates[-1] + pd.Timedelta(days=1)
    plan = v.walk_forward_plan(schedule, as_of=cutoff, train_sessions=30,
                               test_sessions=15, embargo_sessions=2)
    assert plan["holdout_evaluated"] is False
    for fold in plan["folds"]:
        assert pd.Timestamp(fold["train_end"]) < pd.Timestamp(fold["embargo_start"])
        assert pd.Timestamp(fold["embargo_start"]) < pd.Timestamp(fold["test_start"])
        assert pd.Timestamp(fold["test_end"]) < pd.Timestamp(plan["holdout_start"])
    with pytest.raises(ValueError, match="four weeks"):
        v.walk_forward_plan(schedule, as_of=cutoff, holdout_days=7)


def test_manifest_detects_changed_input(tmp_path):
    manifest = tmp_path / "manifest.json"
    (tmp_path / "bars.csv").write_text("changed")
    manifest.write_text(json.dumps({"timestamp_convention":"bar_start", "data_feed":"iex",
        "dataset_kind":"historical", "bars_csv":"bars.csv", "bars_sha256":"wrong"}))
    with pytest.raises(ValueError, match="SHA256"):
        v.load_manifest(manifest)
