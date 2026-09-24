"""Offline, causal research validation. No broker, environment, or production imports.

The execution model is a NEXT-OPEN MARKET PROXY, not a replica of the bot's
limit entries and stop-limit exits. See README.md before interpreting results.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd


ET = "America/New_York"
EXECUTION_MODEL = "next_open_market_proxy"


@dataclass(frozen=True)
class Parameters:
    # Explicit inputs: these defaults are not read from deployed configuration.
    rsi_low: float
    rsi_high: float
    min_relative_volume: float
    stop_loss_pct: float = 0.02
    take_profit_pct: float | None = 0.04
    momentum_continuation: bool = True
    macd_exit: bool = False
    trailing_stop_pct: float | None = None
    feature_lookback: int = 50

    def __post_init__(self):
        if not 0 <= self.rsi_low <= self.rsi_high <= 100:
            raise ValueError("Invalid RSI band")
        if not np.isfinite(self.min_relative_volume) or self.min_relative_volume < 0:
            raise ValueError("Invalid relative-volume threshold")
        if not 0 < self.stop_loss_pct < 1:
            raise ValueError("stop_loss_pct must be a fraction between 0 and 1")
        for value in (self.take_profit_pct, self.trailing_stop_pct):
            if value is not None and not 0 < value < 1:
                raise ValueError("Exit percentages must be fractions between 0 and 1")
        if not isinstance(self.feature_lookback, int) or self.feature_lookback < 27:
            raise ValueError("At least 27 feature bars are required")


@dataclass(frozen=True)
class Assumptions:
    bar_minutes: int = 15
    cost_bps_per_side: float = 2.0
    initial_cash: float = 100_000.0
    notional_per_trade: float = 1_600.0
    start_offset_minutes: int = 15
    flatten_offset_minutes: int = 30

    def __post_init__(self):
        if not isinstance(self.bar_minutes, int) or self.bar_minutes <= 0:
            raise ValueError("bar_minutes must be a positive integer")
        if not 0 <= self.cost_bps_per_side < 10_000:
            raise ValueError("Costs are nonnegative basis points PER SIDE, below 10000")
        if not (np.isfinite(self.initial_cash) and np.isfinite(self.notional_per_trade)
                and self.notional_per_trade > 0 and self.initial_cash > 0):
            raise ValueError("Notional and initial cash must be finite and positive")
        if self.start_offset_minutes < 0 or self.flatten_offset_minutes <= 0:
            raise ValueError("Offsets require start >= 0 and flatten > 0 minutes")
        if any(v % self.bar_minutes for v in
               (self.start_offset_minutes, self.flatten_offset_minutes)):
            raise ValueError("Trading offsets must align with the supplied bars")


def _aware(value, name="timestamp") -> pd.Timestamp:
    timestamp = pd.Timestamp(value)
    if pd.isna(timestamp) or timestamp.tzinfo is None:
        raise ValueError(f"{name} must have an explicit timezone")
    return timestamp.tz_convert(ET)


def validate_bars(bars: pd.DataFrame, bar_minutes: int = 15) -> pd.DataFrame:
    """Reject ambiguous timestamps, mixed feeds/symbols and invalid OHLCV."""
    required = {"open", "high", "low", "close", "volume", "symbol", "data_feed"}
    if bars.empty or not required.issubset(bars.columns):
        raise ValueError(f"Nonempty bars require columns {sorted(required)}")
    if not isinstance(bars.index, pd.DatetimeIndex) or bars.index.tz is None:
        raise ValueError("Bars require a timezone-aware DatetimeIndex")
    if bars.index.hasnans or not bars.index.is_unique or not bars.index.is_monotonic_increasing:
        raise ValueError("Bar timestamps must be valid, unique and ascending")
    if bars["data_feed"].isna().any() or set(bars["data_feed"]) not in ({"iex"}, {"sip"}):
        raise ValueError("Exactly one explicit data_feed, iex or sip, is required")
    if (bars["symbol"].isna().any() or bars["symbol"].nunique() != 1
            or not str(bars["symbol"].iloc[0]).strip()):
        raise ValueError("This simulator requires exactly one nonempty symbol")
    result = bars.copy()
    result.index = result.index.tz_convert(ET)
    for column in ("open", "high", "low", "close", "volume"):
        result[column] = pd.to_numeric(result[column], errors="raise")
        if not np.isfinite(result[column].to_numpy(dtype=float)).all():
            raise ValueError(f"Nonfinite {column}")
    if (result[["open", "high", "low", "close"]] <= 0).any().any():
        raise ValueError("OHLC prices must be positive")
    if (result["volume"] < 0).any():
        raise ValueError("Volume cannot be negative")
    if ((result["low"] > result[["open", "close"]].min(axis=1)).any()
            or (result["high"] < result[["open", "close"]].max(axis=1)).any()
            or (result["low"] > result["high"]).any()):
        raise ValueError("Inconsistent OHLC range")
    index = result.index
    if ((index.second != 0).any() or (index.microsecond != 0).any()
            or (index.nanosecond != 0).any()
            or (((index.hour * 60 + index.minute) % bar_minutes) != 0).any()):
        raise ValueError("Bar starts must align to bar_minutes")
    return result


def validate_schedule(schedule: pd.DataFrame) -> pd.DataFrame:
    """Use supplied exchange sessions, including holidays/early closes; never guess."""
    if schedule.empty or not {"market_open", "market_close"}.issubset(schedule.columns):
        raise ValueError("An explicit exchange schedule is required")
    result = schedule[["market_open", "market_close"]].copy()
    for column in result.columns:
        result[column] = [_aware(value, column) for value in result[column]]
    result = result.sort_values("market_open").reset_index(drop=True)
    opens, closes = result["market_open"], result["market_close"]
    if (closes <= opens).any() or opens.dt.normalize().duplicated().any():
        raise ValueError("Schedule must have one positive-length session per date")
    if not (opens.dt.date == closes.dt.date).all():
        raise ValueError("Only same-day US equity sessions are supported")
    if len(result) > 1 and (opens.iloc[1:].to_numpy() <= closes.iloc[:-1].to_numpy()).any():
        raise ValueError("Exchange sessions overlap")
    return result


def _window_features(prices: np.ndarray, volumes: np.ndarray) -> dict[str, np.ndarray]:
    """Each row is a past-only window; previous/current hist use the SAME window."""
    fast = prices[:, 0].copy()
    slow = fast.copy()
    signal = np.zeros(len(prices))
    hist = signal.copy()
    previous = hist.copy()
    gain = np.maximum(prices[:, 1] - prices[:, 0], 0)
    loss = np.maximum(prices[:, 0] - prices[:, 1], 0)
    for i in range(1, prices.shape[1]):
        fast += (prices[:, i] - fast) * (2 / 13)
        slow += (prices[:, i] - slow) * (2 / 27)
        macd = fast - slow
        signal += (macd - signal) * (2 / 10)
        previous, hist = hist, macd - signal
        if i > 1:
            difference = prices[:, i] - prices[:, i - 1]
            gain += (np.maximum(difference, 0) - gain) / 14
            loss += (np.maximum(-difference, 0) - loss) / 14
    total = gain + loss
    rsi = np.divide(100 * gain, total, out=np.full(len(prices), 50.0), where=total != 0)
    volume_mean = volumes[:, -20:].mean(axis=1)
    relative_volume = np.divide(volumes[:, -1], volume_mean,
                                out=np.full(len(prices), np.nan), where=volume_mean != 0)
    return {"prev_hist": np.round(previous, 6), "macd_hist": np.round(hist, 6),
            "rsi": np.round(rsi, 4), "relative_volume": np.round(relative_volume, 4)}


def baseline_features(bars: pd.DataFrame, lookback: int = 50) -> pd.DataFrame:
    """Reimplement the runtime's rolling-window indicators, without importing it.

    Input must be validated OHLCV. No signals before 27 observations. The
    trailing 50 bars may include extended hours, as in the inspected runtime.
    """
    if lookback < 27:
        raise ValueError("Feature lookback must be at least 27")
    output = pd.DataFrame(np.nan, index=bars.index,
                          columns=["prev_hist", "macd_hist", "rsi", "relative_volume"])
    prices = bars["close"].to_numpy(dtype=float)
    volumes = bars["volume"].to_numpy(dtype=float)
    for n in range(27, min(lookback, len(bars) + 1)):
        values = _window_features(prices[:n][None, :], volumes[:n][None, :])
        output.iloc[n - 1] = [values[column][0] for column in output.columns]
    if len(bars) >= lookback:
        values = _window_features(np.lib.stride_tricks.sliding_window_view(prices, lookback),
                                  np.lib.stride_tricks.sliding_window_view(volumes, lookback))
        for column, data in values.items():
            output.loc[output.index[lookback - 1:], column] = data
    return output


def baseline_signals(features: pd.DataFrame, parameters: Parameters) -> pd.DataFrame:
    """Replicate technical crossover OR 5% momentum continuation entry logic."""
    previous, current = features["prev_hist"], features["macd_hist"]
    candidate = (previous <= 0) & (current > 0)
    if parameters.momentum_continuation:
        candidate |= (previous > 0) & (current > previous * 1.05)
    rsi_ok = features["rsi"].between(parameters.rsi_low, parameters.rsi_high)
    volume_ok = features["relative_volume"] >= parameters.min_relative_volume
    reason = pd.Series("", index=features.index, dtype=object)
    reason.loc[~volume_ok] = "VOLUME_FILTER"
    reason.loc[~rsi_ok] = "RSI_FILTER"
    return pd.DataFrame({"candidate": candidate, "entry": candidate & rsi_ok & volume_ok,
                         "exit": (previous > 0) & (current <= 0), "filter_reason": reason})


def net_return(gross_return: float, cost_bps_per_side: float) -> float:
    """Both sides cost c/10000; use an exact effective-price ratio, not percent units."""
    if not np.isfinite(gross_return) or gross_return <= -1:
        raise ValueError("Gross return must be finite and greater than -1")
    if not 0 <= cost_bps_per_side < 10_000:
        raise ValueError("Invalid per-side basis-point cost")
    cost = cost_bps_per_side / 10_000
    return (1 + gross_return) * (1 - cost) / (1 + cost) - 1


def drawdown_pct(equity, initial_cash: float) -> float:
    """Include starting capital: a loss on the first trade IS a drawdown."""
    curve = np.concatenate(([initial_cash], np.asarray(equity, dtype=float)))
    return float(100 * np.min(curve / np.maximum.accumulate(curve) - 1))


def performance(trades, rejections, daily_equity, bar_equity, initial_cash) -> dict:
    """Account returns use fixed notional and idle cash, never compound full-account trades."""
    returns = np.asarray([trade["net_return"] for trade in trades], dtype=float)
    daily = np.asarray(list(daily_equity.values()), dtype=float)
    daily_returns = np.diff(np.concatenate(([initial_cash], daily))) / np.concatenate(
        ([initial_cash], daily[:-1])) if len(daily) else np.array([])
    sd = float(daily_returns.std(ddof=1)) if len(daily_returns) > 1 else 0.0
    trade_sd = float(returns.std(ddof=1)) if len(returns) > 1 else 0.0
    end_equity = float(daily[-1]) if len(daily) else initial_cash
    return {
        "taken_trades": len(trades), "rejected_signals": len(rejections),
        "candidate_signals": len(trades) + len(rejections),
        "rejection_reasons": dict(Counter(row["reason"] for row in rejections)),
        "net_pnl_usd": end_equity - initial_cash,
        "account_return_pct": 100 * (end_equity / initial_cash - 1),
        "max_drawdown_bar_close_pct": drawdown_pct(bar_equity, initial_cash),
        "max_drawdown_daily_pct": drawdown_pct(daily, initial_cash),
        "daily_sharpe_annualized_252": float(np.sqrt(252) * daily_returns.mean() / sd)
        if sd > 0 else None,
        "trade_return_mean_std_ratio": float(returns.mean() / trade_sd) if trade_sd > 0 else None,
        "win_rate_pct": float(100 * (returns > 0).mean()) if len(returns) else None,
        "mean_trade_return_pct": float(100 * returns.mean()) if len(returns) else None,
        "trading_sessions": len(daily),
        "ambiguous_stop_and_target_bars": sum(trade["ambiguous_bar"] for trade in trades),
    }


def simulate(bars: pd.DataFrame, schedule: pd.DataFrame, parameters: Parameters,
             assumptions: Assumptions = Assumptions(), *, start=None, end=None,
             signals: pd.DataFrame | None = None) -> dict:
    """Single-symbol, intraday market proxy. Raises on incomplete evaluation sessions.

    Orders here are simulated observations, never broker intents. Signals use
    completed bar i; entry and optional MACD exit use open i+1. Stops gap to the
    observed open, ambiguous stop/target bars stop first. A trailing threshold
    uses prior highs only. The scheduled flatten uses its bar OPEN, not close.
    """
    sessions = validate_schedule(schedule)
    end_time = _aware(end) if end is not None else sessions["market_close"].max()
    # Slice BEFORE accessing prices or indicators, preserving an untouched future.
    data = validate_bars(bars.loc[bars.index < end_time], assumptions.bar_minutes)
    start_time = _aware(start) if start is not None else data.index[0].normalize()
    sessions = sessions[(sessions["market_open"] >= start_time)
                        & (sessions["market_close"] <= end_time)]
    if sessions.empty:
        raise ValueError("No complete exchange sessions in evaluation interval")
    if signals is None:
        signals = baseline_signals(baseline_features(data, parameters.feature_lookback), parameters)
    else:
        required = {"candidate", "entry", "exit", "filter_reason"}
        if not required.issubset(signals.columns) or not data.index.isin(signals.index).all():
            raise ValueError("Signals must align to bars and include candidate/entry/exit/filter_reason")
        signals = signals.loc[data.index]
        for column in ("candidate", "entry", "exit"):
            if signals[column].isna().any() or not signals[column].isin([True, False]).all():
                raise ValueError("Signal flags must be boolean, without missing values")
        if (signals["entry"] & ~signals["candidate"]).any():
            raise ValueError("An entry must also be a candidate")
    delta = pd.Timedelta(minutes=assumptions.bar_minutes)
    feed, symbol = str(data["data_feed"].iloc[0]), str(data["symbol"].iloc[0])
    cash = assumptions.initial_cash
    trades, rejected, bar_equity = [], [], []
    daily_equity = {}

    def reject(timestamp, reason):
        rejected.append({"signal_time": timestamp.isoformat(), "reason": reason,
                         "symbol": symbol, "data_feed": feed})

    for session in sessions.itertuples(index=False):
        flatten = session.market_close - pd.Timedelta(minutes=assumptions.flatten_offset_minutes)
        earliest = session.market_open + pd.Timedelta(minutes=assumptions.start_offset_minutes)
        if flatten <= earliest:
            raise ValueError("The trading window is empty for this exchange session")
        expected = pd.date_range(session.market_open, session.market_close, freq=delta, inclusive="left")
        if flatten not in expected:
            raise ValueError("Scheduled flatten does not align to the available bar interval")
        missing = expected.difference(data.index)
        if len(missing):
            raise ValueError(f"Incomplete session {session.market_open.date()}: {len(missing)} missing bars; "
                             f"first {missing[0].isoformat()}")
        position = None
        pending_entry = None
        pending_exit = False

        def close_position(reference, timestamp, reason, ambiguous=False):
            nonlocal position, cash
            gross = reference / position["entry_reference"] - 1
            net = net_return(gross, assumptions.cost_bps_per_side)
            pnl = assumptions.notional_per_trade * net
            cash += pnl
            trades.append({**position, "exit_time": timestamp.isoformat(), "exit_reference": reference,
                           "exit_reason": reason, "gross_return": gross, "net_return": net,
                           "net_pnl_usd": pnl, "ambiguous_bar": bool(ambiguous),
                           "symbol": symbol, "data_feed": feed})
            position = None

        for timestamp in expected:
            row, signal = data.loc[timestamp], signals.loc[timestamp]
            price_open, high, low, close = (float(row[column]) for column in ("open", "high", "low", "close"))
            if position is not None:
                hard_stop = position["entry_reference"] * (1 - parameters.stop_loss_pct)
                stop = max(hard_stop, position["peak"] * (1 - parameters.trailing_stop_pct)) \
                    if parameters.trailing_stop_pct is not None else hard_stop
                target = position["entry_reference"] * (1 + parameters.take_profit_pct) \
                    if parameters.take_profit_pct is not None else np.inf
                if price_open <= stop:
                    close_position(price_open, timestamp, "STOP_GAP")
                elif price_open >= target:
                    close_position(target, timestamp, "TARGET_AT_OPEN")
                elif timestamp >= flatten:
                    close_position(price_open, timestamp, "TIME_EXIT")
                elif pending_exit:
                    close_position(price_open, timestamp, "MACD_NEXT_OPEN")
            pending_exit = False
            if pending_entry is not None:
                if not earliest <= timestamp < flatten:
                    reject(pending_entry, "OUTSIDE_ENTRY_WINDOW")
                elif cash < assumptions.notional_per_trade:
                    reject(pending_entry, "INSUFFICIENT_CASH")
                else:
                    position = {"signal_time": pending_entry.isoformat(), "entry_time": timestamp.isoformat(),
                                "entry_reference": price_open, "peak": price_open}
                pending_entry = None
            if position is not None:
                hard_stop = position["entry_reference"] * (1 - parameters.stop_loss_pct)
                stop = max(hard_stop, position["peak"] * (1 - parameters.trailing_stop_pct)) \
                    if parameters.trailing_stop_pct is not None else hard_stop
                target = position["entry_reference"] * (1 + parameters.take_profit_pct) \
                    if parameters.take_profit_pct is not None else np.inf
                # Intrabar timestamp denotes the containing bar, not an observed fill time.
                if low <= stop:
                    close_position(stop, timestamp, "STOP_INTRABAR", high >= target)
                elif high >= target:
                    close_position(target, timestamp, "TARGET_INTRABAR")
                else:
                    position["peak"] = max(position["peak"], high)
                    pending_exit = bool(parameters.macd_exit and signal["exit"])
            known_at = timestamp + delta
            if bool(signal["candidate"]):
                if not bool(signal["entry"]):
                    reject(known_at, str(signal["filter_reason"]) or "TECHNICAL_FILTER")
                elif not earliest <= known_at < flatten:
                    reject(known_at, "OUTSIDE_ENTRY_WINDOW")
                elif position is not None:
                    reject(known_at, "ALREADY_OPEN")
                else:
                    pending_entry = known_at
            mark = cash
            if position is not None:
                mark += assumptions.notional_per_trade * net_return(
                    close / position["entry_reference"] - 1, assumptions.cost_bps_per_side)
            bar_equity.append(mark)
        if position is not None or pending_entry is not None:
            raise RuntimeError("Unresolved simulated position or pending entry at session end")
        daily_equity[str(session.market_open.date())] = cash
    return {"symbol": symbol, "data_feed": feed, "execution_model": EXECUTION_MODEL,
            "production_execution_equivalence": False, "parameters": asdict(parameters),
            "assumptions": asdict(assumptions), "trades": trades, "rejections": rejected,
            "daily_equity": daily_equity,
            "metrics": performance(trades, rejected, daily_equity, bar_equity, assumptions.initial_cash)}


def walk_forward_plan(schedule: pd.DataFrame, *, as_of, train_sessions=63,
                      test_sessions=21, embargo_sessions=1, holdout_days=28) -> dict:
    """Expanding training, chronological test folds, a pre-test purge and final holdout.

    Positions are intraday and flat at every fold boundary. At least one full
    session is excluded between training outcome scoring and each test window.
    The final 28 calendar days never enter a training or test fold.
    """
    for name, value in (("train_sessions", train_sessions), ("test_sessions", test_sessions),
                        ("embargo_sessions", embargo_sessions), ("holdout_days", holdout_days)):
        if not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    if holdout_days < 28:
        raise ValueError("The protected holdout must be at least four weeks")
    cutoff = _aware(as_of, "as_of")
    sessions = validate_schedule(schedule)
    sessions = sessions[sessions["market_close"] <= cutoff].reset_index(drop=True)
    holdout_start = cutoff.normalize() - pd.DateOffset(days=holdout_days)
    if sessions.empty or cutoff - sessions["market_open"].iloc[0] < pd.Timedelta(days=90):
        raise ValueError("At least 90 calendar days of history are required")
    development = sessions[sessions["market_open"] < holdout_start].reset_index(drop=True)
    holdout = sessions[sessions["market_open"] >= holdout_start]
    if holdout.empty:
        raise ValueError("The provided schedule has no protected holdout sessions")
    folds = []
    for test_index in range(train_sessions + embargo_sessions, len(development), test_sessions):
        train_end_index = test_index - embargo_sessions
        test_end_index = min(test_index + test_sessions, len(development))
        folds.append({"train_start": development["market_open"].iloc[0].isoformat(),
                      "train_end": development["market_close"].iloc[train_end_index - 1].isoformat(),
                      "embargo_start": development["market_open"].iloc[train_end_index].isoformat(),
                      "test_start": development["market_open"].iloc[test_index].isoformat(),
                      "test_end": development["market_close"].iloc[test_end_index - 1].isoformat(),
                      "train_sessions": train_end_index, "test_sessions": test_end_index - test_index})
    if not folds:
        raise ValueError("Insufficient development sessions for one walk-forward fold")
    return {"as_of": cutoff.isoformat(), "holdout_start": holdout_start.isoformat(),
            "holdout_end": cutoff.isoformat(), "holdout_sessions": len(holdout),
            "holdout_evaluated": False, "embargo_sessions": embargo_sessions, "folds": folds}


def run_walk_forward(bars, schedule, candidates: dict[str, Parameters], assumptions=Assumptions(),
                     *, as_of, min_training_trades=20, **plan_options) -> dict:
    """Predeclared candidates selected ONLY on training cash PnL; holdout never evaluated.

    A single frozen baseline is evaluated regardless of its training trade
    count. Multiple candidates require min_training_trades; otherwise cash is
    held for that fold. Ties resolve in the declared candidate order.
    """
    if not candidates or not isinstance(min_training_trades, int) or min_training_trades < 1:
        raise ValueError("Candidates and a positive minimum training trade count are required")
    plan = walk_forward_plan(schedule, as_of=as_of, **plan_options)
    development = bars.loc[bars.index < _aware(plan["holdout_start"])]
    development = validate_bars(development, assumptions.bar_minutes)
    folds, all_trades, all_rejected = [], [], []
    account_cash = assumptions.initial_cash
    account_days = {}
    for fold in plan["folds"]:
        training = {name: simulate(development, schedule, params, assumptions,
                                  start=fold["train_start"], end=fold["train_end"])["metrics"]
                    for name, params in candidates.items()}
        eligible = [name for name, metrics in training.items()
                    if len(candidates) == 1 or metrics["taken_trades"] >= min_training_trades]
        selected = max(eligible, key=lambda name: training[name]["net_pnl_usd"]) if eligible else None
        # Carry real cash across OOS folds so sizing/cash rejection cannot reset silently.
        fold_assumptions = Assumptions(**{**asdict(assumptions), "initial_cash": account_cash})
        if selected is not None:
            test = simulate(development, schedule, candidates[selected], fold_assumptions,
                            start=fold["test_start"], end=fold["test_end"])
        else:
            first = next(iter(candidates.values()))
            cash_signals = baseline_signals(baseline_features(development, first.feature_lookback), first)
            cash_signals["candidate"] = False
            cash_signals["entry"] = False
            test = simulate(development, schedule, first, fold_assumptions, start=fold["test_start"],
                            end=fold["test_end"], signals=cash_signals)
        account_days.update(test["daily_equity"])
        account_cash = list(test["daily_equity"].values())[-1]
        all_trades.extend(test["trades"])
        all_rejected.extend(test["rejections"])
        folds.append({**fold, "training": training, "selected_candidate": selected,
                      "selection_reason": "fixed_baseline" if len(candidates) == 1 else
                      "highest_training_net_pnl" if selected is not None else "insufficient_training_trades",
                      "test": test})
    aggregate = performance(all_trades, all_rejected, account_days,
                            list(account_days.values()), assumptions.initial_cash)
    # Only daily marks are retained across folds; do not relabel these as intraday drawdown.
    aggregate.pop("max_drawdown_bar_close_pct")
    return {"method": "expanding_walk_forward_with_untouched_holdout", "execution_model": EXECUTION_MODEL,
            "production_execution_equivalence": False, "data_feed": str(development["data_feed"].iloc[0]),
            "symbol": str(development["symbol"].iloc[0]), "plan": plan,
            "selection_metric": "training_net_pnl_usd", "min_training_trades": min_training_trades,
            "candidate_parameters": {name: asdict(params) for name, params in candidates.items()},
            "assumptions": asdict(assumptions), "folds": folds, "oos_metrics": aggregate,
            "warnings": ["Market proxy does not model deployed limit fills or stop-limit gap nonfills.",
                         "Single-symbol simulation omits cross-symbol, broker and production risk gates.",
                         "OHLC bars cannot establish intrabar event ordering or execution liquidity.",
                         "Synthetic runs validate software only; paper PnL does not establish live edge.",
                         "Candidate selection and cost assumptions must be frozen before holdout evaluation."]}


def _read_hashed_csv(manifest_path, manifest, key):
    path = (manifest_path.parent / manifest[f"{key}_csv"]).resolve()
    if path.suffix.lower() != ".csv":
        raise ValueError("Offline inputs must be CSV files")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != manifest[f"{key}_sha256"]:
        raise ValueError(f"{key} SHA256 mismatch")
    return pd.read_csv(path)


def _parse_aware_column(values, name):
    if not values.astype(str).str.contains(r"(?:Z|[+-]\d{2}:?\d{2})$", regex=True).all():
        raise ValueError(f"Every {name} must include an explicit timezone")
    return pd.to_datetime(values, utc=True, errors="raise")


def load_manifest(path: Path):
    """No credentials, .env loading or downloads; verify immutable local inputs."""
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("timestamp_convention") != "bar_start":
        raise ValueError("Manifest must declare timestamp_convention='bar_start'")
    if manifest.get("dataset_kind") not in {"historical", "synthetic"}:
        raise ValueError("Declare dataset_kind as historical or synthetic")
    if manifest.get("data_feed") not in {"iex", "sip"}:
        raise ValueError("Manifest requires data_feed=iex or sip")
    bars = _read_hashed_csv(path, manifest, "bars")
    bars.index = pd.DatetimeIndex(_parse_aware_column(bars.pop("timestamp"), "bar timestamp"))
    if set(bars["data_feed"]) != {manifest["data_feed"]} or set(bars["symbol"]) != {manifest["symbol"]}:
        raise ValueError("Manifest feed/symbol does not match all bar records")
    schedule = _read_hashed_csv(path, manifest, "schedule")
    for column in ("market_open", "market_close"):
        schedule[column] = _parse_aware_column(schedule[column], column)
    return manifest, bars, schedule


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    manifest, bars, schedule = load_manifest(args.manifest)
    candidates = {name: Parameters(**values) for name, values in manifest["candidates"].items()}
    assumptions = manifest.get("assumptions", {})
    if "bar_minutes" in assumptions and assumptions["bar_minutes"] != manifest["bar_minutes"]:
        raise ValueError("Conflicting bar_minutes in manifest and assumptions")
    assumptions = {**assumptions, "bar_minutes": manifest["bar_minutes"]}
    results = {}
    for cost in manifest.get("cost_bps_per_side", [0.0, 1.0, 2.0, 5.0]):
        results[str(cost)] = run_walk_forward(
            bars, schedule, candidates, Assumptions(**{**assumptions, "cost_bps_per_side": cost}),
            as_of=manifest["as_of"], **manifest.get("walk_forward", {}))
    output = {"dataset_kind": manifest["dataset_kind"], "manifest": manifest,
              "manifest_sha256": hashlib.sha256(args.manifest.read_bytes()).hexdigest(),
              "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "cost_scenarios_bps_per_side": results, "holdout_evaluated": False}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "dataset_kind": manifest["dataset_kind"],
                      "data_feed": manifest["data_feed"], "holdout_evaluated": False,
                      "cost_scenarios": len(results)}))


if __name__ == "__main__":
    main()
