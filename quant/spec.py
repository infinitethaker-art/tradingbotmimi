"""Frozen research specification.

Everything here was fixed in docs/PROTOCOL.md before the first real-data run.
Changing a value creates a new study: record it as an amendment, do not edit in place.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import product


@dataclass(frozen=True)
class Asset:
    ticker: str
    name: str
    group: str


UNIVERSE: tuple[Asset, ...] = (
    Asset("SPY", "US large-cap equity", "Equity"),
    Asset("EFA", "Developed ex-US equity", "Equity"),
    Asset("EEM", "Emerging-market equity", "Equity"),
    Asset("VNQ", "US real estate", "Real estate"),
    Asset("IEF", "US Treasuries 7-10y", "Rates"),
    Asset("TLT", "US Treasuries 20y+", "Rates"),
    Asset("LQD", "US investment-grade credit", "Credit"),
    Asset("TIP", "US inflation-linked bonds", "Rates"),
    Asset("GLD", "Gold", "Commodities"),
    Asset("DBC", "Broad commodities", "Commodities"),
)
TICKERS: tuple[str, ...] = tuple(a.ticker for a in UNIVERSE)

# Last month whose distributions had settled at both vendors when the protocol was written.
SAMPLE_END = "2026-11-30"

TRADING_DAYS = 252
VOL_WINDOW = 63
COST_BPS = 5.0  # charged per side on traded notional
COST_GRID_BPS = (0.0, 2.0, 5.0, 10.0, 20.0)

# Moskowitz, Ooi & Pedersen appeared in the May 2012 issue of the JFE.
POST_PUBLICATION_START = "2012-06-01"

LOOKBACKS = {
    "tsmom_3m": (63,),
    "tsmom_6m": (126,),
    "tsmom_12m": (252,),
    "tsmom_blend": (63, 126, 252),
}
SMA_WINDOW = 210  # ten months, after Faber (2007)
SIGNALS = (*LOOKBACKS, "sma_10m")
SIZINGS = ("equal", "inverse_vol")
REBALANCES = ("monthly", "weekly")


@dataclass(frozen=True)
class Strategy:
    signal: str
    sizing: str
    rebalance: str

    @property
    def name(self) -> str:
        return f"{self.signal}|{self.sizing}|{self.rebalance}"


PRIMARY = Strategy("tsmom_blend", "inverse_vol", "monthly")
# Same assets, sizing and calendar with the signal switched off. The gap between
# this and PRIMARY is the only thing the trend signal can take credit for.
CONTROL = Strategy("always_on", "inverse_vol", "monthly")
VARIANTS: tuple[Strategy, ...] = tuple(
    Strategy(*combo) for combo in product(SIGNALS, SIZINGS, REBALANCES)
)
# Fixed-weight benchmarks, rebalanced monthly under the same cost model.
BENCHMARKS: dict[str, dict[str, float]] = {
    "60/40": {"SPY": 0.6, "IEF": 0.4},
    "SPY": {"SPY": 1.0},
}

STRESS_WINDOWS: dict[str, tuple[str, str]] = {
    "Global financial crisis": ("2007-10-09", "2009-03-09"),
    "Euro debt / US downgrade": ("2011-04-29", "2011-10-03"),
    "Q4 2018 sell-off": ("2018-09-20", "2018-12-24"),
    "COVID crash": ("2020-02-19", "2020-03-23"),
    "2022 stock-bond sell-off": ("2022-01-03", "2022-10-12"),
    "April 2025 tariff shock": ("2025-02-19", "2025-04-08"),
}

BOOTSTRAP_SAMPLES = 5_000
BOOTSTRAP_MEAN_BLOCK = 21
CSCV_BLOCKS = 16
SEED = 20261224
