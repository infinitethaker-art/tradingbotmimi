import numpy as np
import pandas as pd
import pytest

from quant import data, spec


def frames(days=300):
    index = pd.bdate_range("2020-01-01", periods=days)
    steps = np.random.default_rng(4).normal(0, 0.01, (days, len(spec.TICKERS)))
    prices = pd.DataFrame(100 * np.cumprod(1 + steps, axis=0), index, list(spec.TICKERS))
    yields = pd.Series(4.0, pd.bdate_range("2019-12-01", index[-1]))
    return prices, yields


def test_clean_data_passes_and_is_fingerprinted():
    prices, yields = frames()
    market = data.build(prices, yields)
    assert market.notes == [] and len(market.sha256) == 64
    bumped = prices.copy()
    bumped.iloc[5, 0] *= 1.0001
    assert data.build(bumped, yields).sha256 != market.sha256


@pytest.mark.parametrize("damage, message", [
    (lambda p: p.iloc.__setitem__((50, 2), np.nan), "Missing prices"),
    (lambda p: p.iloc.__setitem__((50, 2), -1.0), "Non-positive"),
    (lambda p: p.iloc.__setitem__((slice(50, None), 2), p.iloc[50:, 2] / 2), "missed split"),
    (lambda p: p.iloc.__setitem__((slice(50, 60), 2), 90.0), "Unchanged"),
])
def test_damaged_prices_are_refused(damage, message):
    prices, yields = frames()
    prices.iloc[45:60, 2] = np.linspace(90, 91, 15)
    damage(prices)
    with pytest.raises(data.DataQualityError, match=message):
        data.build(prices, yields)


def test_a_hole_in_the_calendar_is_refused():
    prices, yields = frames()
    with pytest.raises(data.DataQualityError, match="hole"):
        data.build(prices.drop(prices.index[100:110]), yields)


def test_cash_uses_the_previous_session_yield():
    index = pd.bdate_range("2024-01-01", periods=5)
    yields = pd.Series([4.0, 4.0, 8.0, 8.0, 8.0], index)
    cash = data.cash_accrual(yields, index[1:])
    assert cash.iloc[1] == cash.iloc[0]
    assert cash.iloc[2] > cash.iloc[1]
    assert (1 + cash.iloc[0]) ** 252 - 1 == pytest.approx(0.0414, abs=5e-4)


def chart(closes, stamps, session_end):
    return {"chart": {"result": [{
        "meta": {"exchangeTimezoneName": "America/New_York",
                 "currentTradingPeriod": {"regular": {"end": session_end}}},
        "timestamp": stamps,
        "indicators": {"quote": [{"close": closes}], "adjclose": [{"adjclose": closes}]}}]}}


def test_a_session_in_progress_is_dropped():
    opens = [int(pd.Timestamp(d, tz="America/New_York").timestamp())
             for d in ("2026-12-22 09:30", "2026-12-23 09:30")]
    close = int(pd.Timestamp("2026-12-23 16:00", tz="America/New_York").timestamp())
    payload = chart([1.0, 2.0], opens, close)
    assert len(data.parse_chart(payload, now=close - 60)) == 1
    assert len(data.parse_chart(payload, now=close + 60)) == 2


def test_french_parser_reads_only_the_monthly_block():
    text = ("Created by someone\n\n,Mkt-RF,SMB,RF\n202401,  1.00, -2.00, 0.40\n"
            "202402,  0.50, -99.99, 0.40\n\n Annual Factors\n,Mkt-RF,SMB,RF\n2024, 9, 9, 9\n")
    frame = data.parse_french(text)
    assert list(frame.columns) == ["Mkt-RF", "SMB", "RF"]
    assert len(frame) == 2 and frame.iloc[0, 0] == pytest.approx(0.01)
    assert np.isnan(frame.iloc[1, 1])


def test_alpaca_pages_are_merged_by_date():
    pages = [{"bars": {"SPY": [{"t": "2026-01-02T05:00:00Z", "c": 1.0}]}},
             {"bars": {"SPY": [{"t": "2026-01-05T05:00:00Z", "c": 2.0}],
                       "IEF": [{"t": "2026-01-05T05:00:00Z", "c": 3.0}]}}]
    frame = data.parse_alpaca(pages)
    assert frame["SPY"].tolist() == [1.0, 2.0]
    assert np.isnan(frame["IEF"].iloc[0])


def test_alpaca_source_needs_credentials(monkeypatch):
    monkeypatch.delenv("ALPACA_API_KEY", raising=False)
    with pytest.raises(data.DataQualityError, match="ALPACA_API_KEY"):
        data.fetch_alpaca(pd.Timestamp("2026-01-02"))


def test_package_has_no_route_to_a_broker():
    """Only the market-data host may appear; trading hosts, SDKs and runtime imports may not."""
    forbidden = ("paper-api", "api.alpaca.markets", "/orders", "import alpaca", "from alpaca",
                 "from tools", "import tools", "from scheduler", "import scheduler")
    for path in (data.ROOT / "quant").glob("*.py"):
        text = path.read_text(encoding="utf-8").replace("data.alpaca.markets", "")
        for item in forbidden:
            assert item not in text, f"{item} in {path.name}"
