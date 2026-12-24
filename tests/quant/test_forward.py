import json

import numpy as np
import pandas as pd
import pytest

from quant import engine, forward, spec
from quant.data import Market
from tests.quant.test_engine import make_market

FAR = pd.Timestamp("2100-01-01", tz="UTC")
NOW = pd.Timestamp("2026-01-01", tz="UTC")


def cut(market, position):
    return Market(market.prices.iloc[:position], market.cash.iloc[:position], "test")


def day_by_day(market, first, last):
    index, entries = market.prices.index, []
    for position in range(first, last):
        entries += forward.advance(entries, cut(market, position), index[position], FAR, NOW)
    return entries


def test_forward_record_equals_the_backtest_engine():
    """Same decisions, same fills: recording daily must reproduce the research accounting."""
    market = make_market(days=420)
    index = market.prices.index
    start = index.get_loc(engine.first_decision(market))
    entries = day_by_day(market, start + 1, len(index))
    for name, rule in (("primary", spec.PRIMARY), ("control", spec.CONTROL)):
        expected = engine.run(market, rule).net
        actual = pd.Series({pd.Timestamp(e["date"]): e["books"][name]["net"] for e in entries[1:]})
        shared = actual.index.intersection(expected.index)
        assert len(shared) > 100
        assert np.allclose(actual[shared], expected[shared], atol=1e-15)


def test_catching_up_gives_the_same_money_but_flags_late_decisions():
    market = make_market(days=420)
    index = market.prices.index
    daily = day_by_day(market, 300, 400)
    opening = forward.advance([], cut(market, 300), index[300], FAR, NOW)
    catch_up = opening + forward.advance(opening, cut(market, 399), index[399], FAR, NOW)
    assert [e["books"]["primary"]["nav"] for e in daily] == \
           [e["books"]["primary"]["nav"] for e in catch_up]
    assert {e["decision"] for e in daily} == {None, "on_time"}
    assert "late" in {e["decision"] for e in catch_up}


def test_recording_after_the_fill_is_late():
    market = make_market(days=300)
    after = pd.Timestamp("2020-01-01", tz="UTC")
    entry = forward.advance([], market, FAR.tz_localize(None), after, NOW)[0]
    assert entry["decision"] == "late"


@pytest.fixture
def ledger(tmp_path):
    entries = day_by_day(make_market(days=310), 300, 310)
    path = tmp_path / "ledger.jsonl"
    path.write_text("".join(forward._line(e) + "\n" for e in entries), encoding="utf-8")
    return path


def test_chain_survives_a_round_trip_and_detects_tampering(ledger):
    assert len(forward.read(ledger)) == 10
    lines = ledger.read_text().splitlines()
    altered = json.loads(lines[4])
    altered["books"]["primary"]["nav"] += 1
    ledger.write_text("\n".join([*lines[:4], forward._line(altered), *lines[5:]]))
    with pytest.raises(forward.LedgerError, match="line 6"):
        forward.read(ledger)
    ledger.write_text("\n".join(lines[:4] + lines[5:]))
    with pytest.raises(forward.LedgerError, match="line 5"):
        forward.read(ledger)


def test_changing_the_strategy_invalidates_the_record(ledger, monkeypatch):
    monkeypatch.setattr(spec, "VOL_WINDOW", 21)
    with pytest.raises(forward.LedgerError, match="changed"):
        forward.read(ledger)


def test_restated_prices_are_measured_not_absorbed(ledger):
    market = make_market(days=310)
    entries = forward.read(ledger)
    clean = forward.revisions(entries, market)
    assert clean["largest_revision_bps"] == 0
    assert clean["restated_nav"]["primary"] == pytest.approx(entries[-1]["books"]["primary"]["nav"], abs=0.01)
    market.prices.iloc[305:, 4] *= 1.01
    changed = forward.revisions(entries, market)
    assert changed["largest_revision_bps"] > 1
    assert changed["restated_nav"]["control"] > clean["restated_nav"]["control"]


@pytest.mark.parametrize("now, done, following", [
    ("2026-12-24 03:30", "2026-12-23", "2026-12-24"),   # overnight
    ("2026-12-24 18:10", "2026-12-23", "2026-12-24"),   # early close, not yet settled
    ("2026-12-24 19:00", "2026-12-24", "2026-12-28"),   # after a 13:00 close
    ("2026-12-26 12:00", "2026-12-24", "2026-12-28"),   # Christmas weekend
])
def test_calendar_handles_holidays_and_early_closes(now, done, following):
    last, upcoming, close = forward.calendar(pd.Timestamp(now, tz="UTC"))
    assert (str(last.date()), str(upcoming.date())) == (done, following)
    assert close > pd.Timestamp(now, tz="UTC") - forward.SETTLE
