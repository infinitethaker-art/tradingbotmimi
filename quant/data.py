"""Free daily prices with explicit quality gates.

Two price sources, both total-return adjusted:

* ``yahoo``  - full ETF history, no key. For occasional local research runs only;
  Yahoo's terms restrict automated collection, so scheduled jobs must not use it.
* ``alpaca`` - the official free market-data API (consolidated tape, 2016 onwards).
  Drives the scheduled forward record. This is a data endpoint, not a trading one.

Cash earns the 13-week bill rate published by the US Treasury. Raw data is cached
under ``.tmp/quant`` and never committed: the repository publishes derived results
and a SHA-256 of the inputs.
"""
from __future__ import annotations

import hashlib
import io
import os
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from quant import spec

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".tmp" / "quant"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
ALPACA_URL = "https://data.alpaca.markets/v2/stocks/bars"
TREASURY_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                "daily-treasury-rates.csv/{year}/all")
FRENCH_URL = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/{name}_CSV.zip"
HEADERS = {"User-Agent": "Mozilla/5.0 (research script)"}
MAX_DAILY_MOVE = 0.35


class DataQualityError(RuntimeError):
    """Raised when inputs are not fit to compute results from."""


@dataclass
class Market:
    """Aligned inputs. ``returns`` are total returns; ``cash`` is the daily T-bill accrual."""

    prices: pd.DataFrame
    cash: pd.Series
    sha256: str
    notes: list[str] = field(default_factory=list)

    @property
    def returns(self) -> pd.DataFrame:
        return self.prices.pct_change(fill_method=None)


def _get(url: str, params: dict | None = None, headers: dict | None = None,
         attempts: int = 4) -> requests.Response:
    for attempt in range(attempts):
        try:
            response = requests.get(url, params=params, headers=headers or HEADERS, timeout=30)
            response.raise_for_status()
            return response
        except requests.RequestException as error:
            status = getattr(error.response, "status_code", None)
            permanent = status is not None and 400 <= status < 500 and status != 429
            if permanent or attempt == attempts - 1:
                raise
            time.sleep(2 ** (attempt + 1))
    raise AssertionError("unreachable")


def parse_chart(payload: dict, now: float | None = None) -> pd.Series:
    """Adjusted closes indexed by exchange date, dropping a session still in progress."""
    result = payload["chart"]["result"][0]
    meta = result["meta"]
    zone = meta["exchangeTimezoneName"]
    quote = result["indicators"]["quote"][0]["close"]
    adjusted = result["indicators"].get("adjclose", [{}])[0].get("adjclose") or quote
    stamps = pd.to_datetime(result["timestamp"], unit="s", utc=True).tz_convert(zone)
    series = pd.Series(adjusted, index=stamps.tz_localize(None).normalize(), dtype=float)
    session_end = (meta.get("currentTradingPeriod") or {}).get("regular", {}).get("end")
    now = time.time() if now is None else now
    if session_end and len(series):
        end = pd.Timestamp(session_end, unit="s", tz="UTC").tz_convert(zone)
        if now < session_end and series.index[-1] == end.tz_localize(None).normalize():
            series = series.iloc[:-1]
    series = series.dropna()
    return series[~series.index.duplicated(keep="last")]


def fetch_yahoo() -> pd.DataFrame:
    params = {"period1": 0, "period2": 4102444800, "interval": "1d", "events": "div,split"}
    columns = {}
    for symbol in spec.TICKERS:
        columns[symbol] = parse_chart(_get(CHART_URL.format(symbol=symbol), params).json())
        time.sleep(0.25)
    return pd.DataFrame(columns)


def parse_alpaca(pages: list[dict]) -> pd.DataFrame:
    closes: dict[str, dict] = {}
    for page in pages:
        for symbol, bars in (page.get("bars") or {}).items():
            closes.setdefault(symbol, {}).update({bar["t"][:10]: bar["c"] for bar in bars})
    frame = pd.DataFrame(closes)
    frame.index = pd.to_datetime(frame.index)
    return frame.sort_index()


def fetch_alpaca(end: pd.Timestamp, start: str = "2016-01-04") -> pd.DataFrame:
    """Consolidated daily bars through ``end``, which must be a completed session."""
    try:
        headers = {"APCA-API-KEY-ID": os.environ["ALPACA_API_KEY"],
                   "APCA-API-SECRET-KEY": os.environ["ALPACA_SECRET_KEY"]}
    except KeyError as missing:
        raise DataQualityError(f"Set {missing} to use the alpaca source") from None
    # The free plan refuses any window touching the last 15 minutes of consolidated data.
    until = min(end.tz_localize("America/New_York") + pd.Timedelta(days=1),
                pd.Timestamp.now(tz="America/New_York") - pd.Timedelta(minutes=20))
    params = {"symbols": ",".join(spec.TICKERS), "timeframe": "1Day", "adjustment": "all",
              "feed": "sip", "start": start, "end": until.isoformat(timespec="seconds"),
              "limit": 10000}
    pages = []
    while True:
        page = _get(ALPACA_URL, params, headers).json()
        pages.append(page)
        if not page.get("next_page_token"):
            break
        params["page_token"] = page["next_page_token"]
    return parse_alpaca(pages).loc[:end]


def fetch_yields(first_year: int, last_year: int) -> pd.Series:
    """13-week Treasury bill discount rate, percent per year."""
    parts = []
    for year in range(first_year, last_year + 1):
        params = {"type": "daily_treasury_bill_rates", "field_tdr_date_value": year,
                  "_format": "csv"}
        text = _get(TREASURY_URL.format(year=year), params).text
        if text.startswith("Date"):  # an empty body is normal in the first days of January
            frame = pd.read_csv(io.StringIO(text), index_col="Date", parse_dates=True)
            parts.append(frame["13 WEEKS BANK DISCOUNT"])
    return pd.concat(parts).sort_index().dropna().rename("yield")


def cash_accrual(yields: pd.Series, index: pd.DatetimeIndex) -> pd.Series:
    """Daily simple return on T-bills using only the previous session's quoted yield."""
    known = yields.reindex(yields.index.union(index)).ffill().shift(1)
    discount = known.reindex(index) / 100
    price = 1 - discount * 91 / 360
    return ((1 / price) ** (1 / 63) - 1).rename("cash")


def check(prices: pd.DataFrame, yields: pd.Series) -> list[str]:
    """Fail on defects that would corrupt results; return notes for harmless ones."""
    if list(prices.columns) != list(spec.TICKERS):
        raise DataQualityError("Universe columns are missing or out of order")
    if not prices.index.is_monotonic_increasing or not prices.index.is_unique:
        raise DataQualityError("Dates must be unique and ascending")
    if prices.isna().any().any():
        gaps = prices.isna().sum()
        raise DataQualityError(f"Missing prices: {gaps[gaps > 0].to_dict()}")
    if (prices <= 0).any().any():
        raise DataQualityError("Non-positive price")
    moves = prices.pct_change(fill_method=None).abs()
    if (moves > MAX_DAILY_MOVE).any().any():
        raise DataQualityError(f"Daily move above {MAX_DAILY_MOVE:.0%}: check for a missed split")
    longest_gap = int(prices.index.to_series().diff().dt.days.max())
    if longest_gap > 7:
        raise DataQualityError(f"{longest_gap}-day hole in the price history")
    stale = (moves == 0).rolling(5).sum().eq(5).any()
    if stale.any():
        raise DataQualityError(f"Unchanged for five sessions: {list(stale[stale].index)}")
    if yields.reindex(prices.index).isna().mean() > 0.05:
        raise DataQualityError("Cash yield is missing on more than 5% of sessions")
    missing = int(yields.reindex(prices.index).isna().sum())
    return [f"Cash yield carried forward on {missing} sessions"] if missing else []


def fingerprint(prices: pd.DataFrame, yields: pd.Series) -> str:
    """Identify one download. A later one differs, because each dividend rescales old prices."""
    digest = hashlib.sha256()
    digest.update(prices.to_csv(float_format="%.6f").encode())
    digest.update(yields.to_csv(float_format="%.6f").encode())
    return digest.hexdigest()


def build(prices: pd.DataFrame, yields: pd.Series) -> Market:
    """Trim to the common history, apply the quality gate and attach cash returns."""
    start = max(prices[c].first_valid_index() for c in prices)
    end = min(prices[c].last_valid_index() for c in prices)
    prices = prices.loc[start:end, list(spec.TICKERS)]
    yields = yields.loc[start - pd.Timedelta(days=10):end]
    notes = check(prices, yields)
    cash = cash_accrual(yields, prices.index)
    if cash.isna().any():
        raise DataQualityError("No cash yield before the first session")
    return Market(prices, cash, fingerprint(prices, yields), notes)


def load(source: str = "yahoo", end: pd.Timestamp | None = None, refresh: bool = False) -> Market:
    CACHE.mkdir(parents=True, exist_ok=True)
    price_file, yield_file = CACHE / f"{source}_prices.csv", CACHE / f"{source}_yields.csv"
    if refresh or not (price_file.exists() and yield_file.exists()):
        if source == "yahoo":
            prices = fetch_yahoo()
        elif source == "alpaca":
            prices = fetch_alpaca(pd.Timestamp.now().normalize() - pd.Timedelta(days=1)
                                  if end is None else end)
        else:
            raise ValueError(f"Unknown source: {source}")
        common = max(prices[c].first_valid_index() for c in prices)
        yields = fetch_yields(common.year - 1, prices.index[-1].year)
        build(prices, yields)  # never cache a download that fails the gate
        prices.to_csv(price_file)
        yields.to_csv(yield_file)
    prices = pd.read_csv(price_file, index_col=0, parse_dates=True)
    yields = pd.read_csv(yield_file, index_col=0, parse_dates=True).iloc[:, 0]
    if end is not None:
        prices = prices.loc[:end]
    return build(prices, yields)


def parse_french(text: str) -> pd.DataFrame:
    """Monthly block of a Ken French CSV as decimals, indexed by month end."""
    rows, header, started = [], None, False
    for line in text.splitlines():
        cells = [c.strip() for c in line.split(",")]
        if len(cells) > 1 and cells[0] == "" and header is None:
            header = cells[1:]
        elif header and len(cells[0]) == 6 and cells[0].isdigit():
            started = True
            rows.append(cells[: len(header) + 1])
        elif started:
            break  # the annual block follows the monthly one
    if not rows:
        raise DataQualityError("No monthly rows found in the factor file")
    frame = pd.DataFrame(rows, columns=["month", *header]).set_index("month").astype(float)
    frame.index = pd.PeriodIndex(frame.index, freq="M")
    return frame.where(frame > -99).div(100)


def load_french(refresh: bool = False) -> pd.DataFrame:
    """Fama-French five factors plus momentum, monthly."""
    CACHE.mkdir(parents=True, exist_ok=True)
    frames = []
    for name in ("F-F_Research_Data_5_Factors_2x3", "F-F_Momentum_Factor"):
        path = CACHE / f"{name}.csv"
        if refresh or not path.exists():
            archive = zipfile.ZipFile(io.BytesIO(_get(FRENCH_URL.format(name=name)).content))
            path.write_bytes(archive.read(archive.namelist()[0]))
        frames.append(parse_french(path.read_text(encoding="latin-1")))
    joined = frames[0].join(frames[1], how="inner").dropna()
    if not np.isfinite(joined.to_numpy()).all():
        raise DataQualityError("Non-finite factor data")
    return joined
