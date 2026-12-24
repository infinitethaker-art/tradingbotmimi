"""Forward paper record: simulated money, decisions written before their fill price exists.

``forward/ledger.jsonl`` is append-only. Each line carries the SHA-256 of the line before
it, so editing an earlier entry breaks the chain. It cannot protect the newest line or stop a
full rewrite; the pushed git history is what anchors the record. Accounting goes through the
same ``Book.step`` as the backtest.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from itertools import pairwise
from pathlib import Path

import numpy as np
import pandas as pd

from quant import data, engine, spec

LEDGER = data.ROOT / "forward" / "ledger.jsonl"
START_NAV = 100_000.0
GENESIS = "0" * 64
SETTLE = pd.Timedelta(minutes=45)  # wait after the close for the closing auction print


class LedgerError(RuntimeError):
    """Raised when the record is broken or no longer matches the specification."""


def books() -> dict[str, spec.Strategy | dict[str, float]]:
    return {"primary": spec.PRIMARY, "control": spec.CONTROL, "60/40": spec.BENCHMARKS["60/40"]}


def spec_hash() -> str:
    parts = [spec.TICKERS, repr(spec.PRIMARY), repr(spec.CONTROL), spec.BENCHMARKS["60/40"],
             spec.LOOKBACKS, spec.VOL_WINDOW, spec.COST_BPS]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def calendar(now: pd.Timestamp) -> tuple[pd.Timestamp, pd.Timestamp, pd.Timestamp]:
    """Last completed NYSE session, the next one, and the next one's closing time (UTC)."""
    import pandas_market_calendars as mcal

    schedule = mcal.get_calendar("NYSE").schedule(now.date() - dt.timedelta(days=12),
                                                  now.date() + dt.timedelta(days=12))
    done = schedule[schedule["market_close"] + SETTLE <= now]
    ahead = schedule[schedule["market_close"] + SETTLE > now]
    return done.index[-1], ahead.index[0], ahead["market_close"].iloc[0]


def _line(entry: dict) -> str:
    return json.dumps(entry, sort_keys=True, separators=(",", ":"))


def read(path: Path = LEDGER) -> list[dict]:
    """Load the ledger and verify the whole hash chain."""
    if not path.exists():
        return []
    entries, previous = [], GENESIS
    for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        entry = json.loads(text)
        if entry["previous"] != previous:
            raise LedgerError(f"Hash chain broken at line {number}")
        previous = hashlib.sha256(text.encode()).hexdigest()
        entries.append(entry)
    if entries and entries[0]["spec"] != spec_hash():
        raise LedgerError("The strategy changed after the record began; start a new ledger")
    return entries


def _targets(market: data.Market, day: pd.Timestamp) -> dict[str, np.ndarray]:
    result = {}
    for name, rule in books().items():
        if isinstance(rule, spec.Strategy):
            result[name] = engine.target_weights(market, rule).loc[day].to_numpy()
        else:
            result[name] = np.array([rule.get(t, 0.0) for t in spec.TICKERS])
        if not np.isfinite(result[name]).all():
            raise LedgerError(f"Undefined target for {name} on {day.date()}")
    return result


def _named(weights: np.ndarray) -> dict[str, float]:
    return dict(zip(spec.TICKERS, map(float, weights), strict=True))


def _restore(entries: list[dict]) -> dict[str, engine.Book]:
    state = {}
    for name, saved in entries[-1]["books"].items():
        pending = saved["target"]
        state[name] = engine.Book(
            np.array([saved["weights"][t] for t in spec.TICKERS]), saved["nav"],
            None if pending is None else np.array([pending[t] for t in spec.TICKERS]))
    return state


def advance(entries: list[dict], market: data.Market, next_session: pd.Timestamp,
            next_close: pd.Timestamp, now: pd.Timestamp) -> list[dict]:
    """New entries for every session not yet recorded. ``entries`` is not modified."""
    index = market.prices.index
    decisions = set(engine.rebalance_days(index, "monthly", next_session))
    if entries:
        state = _restore(entries)
        last = pd.Timestamp(entries[-1]["date"])
        if last not in index:
            raise LedgerError(f"Price history no longer contains {last.date()}")
        todo = index[index > last]
        previous = hashlib.sha256(_line(entries[-1]).encode()).hexdigest()
    else:
        state = {name: engine.Book(np.zeros(len(spec.TICKERS)), START_NAV) for name in books()}
        todo, previous = index[-1:], GENESIS
    returns, fresh = market.returns, []
    for day in todo:
        opening = not entries and not fresh
        rows = {}
        for name, book in state.items():
            rows[name] = ({"net": 0.0, "turnover": 0.0, "cost": 0.0} if opening else
                          book.step(returns.loc[day].to_numpy(), float(market.cash[day]),
                                    spec.COST_BPS))
        decided = opening or day in decisions
        if decided:
            for name, target in _targets(market, day).items():
                state[name].pending = target
        entry = {
            "date": str(day.date()), "recorded_at": now.isoformat(timespec="seconds"),
            "previous": previous, "cash_return": 0.0 if opening else float(market.cash[day]),
            # Late means the fill price was already knowable when the decision was recorded.
            "decision": ("on_time" if day == index[-1] and now < next_close else "late")
                        if decided else None,
            "books": {name: {"nav": book.nav, "net": rows[name]["net"],
                             "turnover": rows[name]["turnover"], "cost": rows[name]["cost"],
                             "weights": _named(book.weights),
                             "target": None if book.pending is None else _named(book.pending)}
                      for name, book in state.items()},
        }
        if opening:
            entry["spec"] = spec_hash()
        previous = hashlib.sha256(_line(entry).encode()).hexdigest()
        fresh.append(entry)
    return fresh


def revisions(entries: list[dict], market: data.Market) -> dict:
    """Compare the record with today's vendor data; late dividends show up here.

    The ledger keeps what was known at the time. The restated value is published beside it.
    """
    worst, restated = 0.0, {name: START_NAV for name in entries[0]["books"]}
    for before, after in pairwise(entries):
        day = pd.Timestamp(after["date"])
        if day not in market.returns.index:
            raise LedgerError(f"Price history no longer contains {day.date()}")
        for name, saved in before["books"].items():
            book = engine.Book(np.array([saved["weights"][t] for t in spec.TICKERS]))
            if saved["target"] is not None:
                book.pending = np.array([saved["target"][t] for t in spec.TICKERS])
            row = book.step(market.returns.loc[day].to_numpy(), after["cash_return"], spec.COST_BPS)
            worst = max(worst, abs(row["net"] - after["books"][name]["net"]) * 1e4)
            restated[name] *= 1 + row["net"]
    return {"as_of": entries[-1]["date"], "largest_revision_bps": round(worst, 3),
            "restated_nav": {name: round(nav, 2) for name, nav in restated.items()}}


def update(path: Path = LEDGER, now: pd.Timestamp | None = None) -> dict:
    """Fetch data, record every missing session and return a short status."""
    now = pd.Timestamp.now(tz="UTC") if now is None else now
    done, next_session, next_close = calendar(now)
    entries = read(path)
    if entries and pd.Timestamp(entries[-1]["date"]) >= done:
        return {"added": 0, "last": entries[-1]["date"], "entries": len(entries)}
    market = data.load("alpaca", end=done, refresh=True)
    if market.prices.index[-1] != done:
        raise data.DataQualityError(f"Prices stop at {market.prices.index[-1].date()}, "
                                    f"expected {done.date()}")
    fresh = advance(entries, market, next_session, next_close, now)
    path.parent.mkdir(exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.writelines(_line(entry) + "\n" for entry in fresh)
    everything = read(path)
    status = revisions(everything, market)
    path.with_name("status.json").write_text(json.dumps(status, indent=1, sort_keys=True) + "\n",
                                             encoding="utf-8", newline="\n")
    return {"added": len(fresh), "last": everything[-1]["date"], "entries": len(everything), **status}
