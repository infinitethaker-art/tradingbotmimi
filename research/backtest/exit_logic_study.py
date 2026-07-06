"""
Exit-Logic Study — can a better exit lift breakeven slippage above the spread?
=============================================================================
Research only. No production change. ISOLATION RULE: no imports from tools/ or scheduler/.

The costed backtest (2026-06-20) showed the deployed exit (SL -2% / TP +4% / MACD-cross / time-exit
at 15:30) has a breakeven of only ~2.4 bps/side on SPY — i.e. it sits ON the live spread, so net
expectancy after real costs ≈ 0. Diagnosis: TP +4% never fires on index ETFs, so winners are capped
at whatever drift survives to the time-exit while losers take the full -2% stop (capped-win/full-loss).

This script holds the ENTRY signal fixed (deployed: MACD-hist crossup, RSI 35–70, rel-vol ≥1.1) and
sweeps the EXIT logic, scoring each variant by the metric that matters: BREAKEVEN BPS/SIDE (and net
total return after a realistic 2 bps/side). Goal = an exit whose breakeven clears the live spread
(~1–2 bps on SPY/QQQ) with margin, not one that merely sits on it.

Walk-forward OOS (3-mo warmup, monthly folds), SPY + QQQ, 15-min IEX, 13 months.
Run from project root:  python research/backtest/exit_logic_study.py
"""
import datetime
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
from dotenv import load_dotenv
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")

SYMBOLS         = ["SPY", "QQQ"]
BAR_MINUTES     = 15
MACD_FAST, MACD_SLOW, MACD_SIGNAL_WIN = 12, 26, 9
RSI_PERIOD      = 14
RSI_LOW, RSI_HIGH = 35.0, 70.0      # DEPLOYED (entry held fixed)
MIN_REL_VOL     = 1.1               # DEPLOYED
REL_VOL_WINDOW  = 20
HISTORY_MONTHS, WARMUP_MONTHS = 13, 3
HEAD_COST_BPS   = 2.0               # realistic round-trip reference (per side)

# Exit variants: (name, stop_pct, tp_pct|None, trail_pct|None, use_macd_exit)
VARIANTS = [
    ("baseline  SL2/TP4/macd",      0.02, 0.04, None, True),
    ("TP1.0     SL2/TP1.0/macd",    0.02, 0.010, None, True),
    ("TP0.75    SL2/TP0.75/macd",   0.02, 0.0075, None, True),
    ("TP0.5     SL2/TP0.5/macd",    0.02, 0.005, None, True),
    ("trail1.0  SL2/trail1.0",      0.02, None, 0.010, False),
    ("trail0.75 SL2/trail0.75",     0.02, None, 0.0075, False),
    ("trail0.5  SL2/trail0.5",      0.02, None, 0.005, False),
    ("combo     SL2/TP1.5/trail1.0",0.02, 0.015, 0.010, False),
    ("tightSL1  SL1/TP1.0/macd",    0.01, 0.010, None, True),
]


def fetch_bars(client, symbol, feed):
    end = datetime.datetime.now(datetime.timezone.utc)
    start = end - datetime.timedelta(days=HISTORY_MONTHS * 32)
    resp = client.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbol, timeframe=TimeFrame(BAR_MINUTES, TimeFrameUnit.Minute),
        start=start, end=end, feed=feed, adjustment="raw"))
    bars = resp.data.get(symbol, [])
    if not bars:
        return None
    df = pd.DataFrame(
        [{"open": float(b.open), "high": float(b.high), "low": float(b.low),
          "close": float(b.close), "volume": int(b.volume)} for b in bars],
        index=pd.DatetimeIndex([b.timestamp for b in bars])).sort_index()
    df.index = df.index.tz_convert("America/New_York")
    return df


def add_indicators(df):
    df = df.copy()
    macd = (df["close"].ewm(span=MACD_FAST, adjust=False).mean()
            - df["close"].ewm(span=MACD_SLOW, adjust=False).mean())
    df["macd_hist"] = macd - macd.ewm(span=MACD_SIGNAL_WIN, adjust=False).mean()
    delta = df["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / RSI_PERIOD, adjust=False).mean()
    loss = delta.clip(upper=0).abs().ewm(alpha=1 / RSI_PERIOD, adjust=False).mean()
    df["rsi"] = (100 - 100 / (1 + gain / loss.replace(0, np.nan))).fillna(50.0)
    df["rel_vol"] = df["volume"] / df["volume"].rolling(REL_VOL_WINDOW).mean()
    return df


def _in_session(idx):
    hm = np.asarray(idx.hour) * 60 + np.asarray(idx.minute)
    return (hm >= 9 * 60 + 45) & (hm <= 15 * 60 + 45)


def simulate(entry_ok, close, high, low, hist, in_sess,
             stop_pct, tp_pct, trail_pct, use_macd_exit):
    """One-position-at-a-time. Enter at close[i] when flat/in-session/entry_ok.
    Exit priority per bar: hard stop -> trailing stop -> take-profit -> MACD crossunder -> EOD.
    Trailing uses the high-water mark from PRIOR bars (no same-bar lookahead). Returns gross returns."""
    n = len(close)
    trades, in_pos, epx, ei, peak = [], False, 0.0, 0, 0.0
    for i in range(1, n):
        if in_pos and not in_sess[i]:                       # time-exit (EOD flatten)
            trades.append((ei, (close[i - 1] - epx) / epx))
            in_pos = False
            continue
        if not in_sess[i]:
            continue
        if in_pos:
            hard_sl = epx * (1 - stop_pct)
            if low[i] <= hard_sl:                           # hard stop
                trades.append((ei, -stop_pct)); in_pos = False
            elif trail_pct is not None and low[i] <= peak * (1 - trail_pct):  # trailing stop
                trades.append((ei, (peak * (1 - trail_pct) - epx) / epx)); in_pos = False
            elif tp_pct is not None and high[i] >= epx * (1 + tp_pct):        # take-profit
                trades.append((ei, tp_pct)); in_pos = False
            elif use_macd_exit and hist[i - 1] > 0.0 >= hist[i]:             # MACD crossunder
                trades.append((ei, (close[i] - epx) / epx)); in_pos = False
            else:
                peak = max(peak, high[i])                    # update HWM for next bar
        if in_pos:
            continue
        if entry_ok[i]:
            epx, ei, in_pos, peak = close[i], i, True, high[i]
    return trades


def metrics(net, stop_ref=0.02):
    if len(net) == 0:
        return {"n": 0, "win_pct": None, "avg_R": None, "sharpe": None,
                "total_ret_pct": None, "max_dd_pct": None}
    R = net / stop_ref
    eq = np.cumprod(1 + net)
    dd = float((eq / np.maximum.accumulate(eq) - 1).min())
    sd = float(R.std())
    return {"n": int(len(net)), "win_pct": round(float((net > 0).mean() * 100), 1),
            "avg_R": round(float(R.mean()), 4),
            "sharpe": round(float(R.mean()) / sd, 3) if sd > 0 else None,
            "total_ret_pct": round(float((eq[-1] - 1) * 100), 2),
            "max_dd_pct": round(dd * 100, 2)}


def main():
    feed = os.environ.get("ALPACA_DATA_FEED", "iex")
    client = StockHistoricalDataClient(
        api_key=os.environ["ALPACA_API_KEY"], secret_key=os.environ["ALPACA_SECRET_KEY"])
    print(f"\nExit-Logic Study | entry held = deployed (MACDx, RSI 35-70, relvol>=1.1) | 15m {feed} | "
          f"{HISTORY_MONTHS}mo walk-fwd OOS")

    results = {}
    for sym in SYMBOLS:
        df = fetch_bars(client, sym, feed)
        if df is None or len(df) < 300:
            print(f"  {sym}: insufficient data"); continue
        df = add_indicators(df)
        close = df["close"].to_numpy(); high = df["high"].to_numpy(); low = df["low"].to_numpy()
        hist = df["macd_hist"].to_numpy(); rsi = df["rsi"].to_numpy(); rv = df["rel_vol"].to_numpy()
        in_sess = _in_session(df.index)
        periods = df.index.tz_localize(None).to_period("M")
        oos_set = set(str(p) for p in periods.unique().sort_values()[WARMUP_MONTHS:])
        oos_bar = np.array([str(p) in oos_set for p in periods])
        prev = np.concatenate([[np.nan], hist[:-1]])
        entry = ((prev <= 0) & (hist > 0) & (rsi >= RSI_LOW) & (rsi <= RSI_HIGH)
                 & (~np.isnan(rv)) & (rv >= MIN_REL_VOL) & in_sess)

        print(f"\n  === {sym} ===  OOS folds {len(oos_set)}")
        print(f"  {'variant':<28}{'N':>4}{'win%':>6}{'grossTot%':>10}{'breakevenBp':>12}"
              f"{'net@2bp%':>9}{'net@2bpSh':>10}{'maxDD%':>8}")
        print("  " + "-" * 92)
        results[sym] = {}
        for (name, sl, tp, tr, macd_x) in VARIANTS:
            trades = simulate(entry, close, high, low, hist, in_sess, sl, tp, tr, macd_x)
            oos = np.array([gr for (ei, gr) in trades if oos_bar[ei]])
            g = metrics(oos, stop_ref=sl)
            be = round(float(oos.mean()) / 2 * 1e4, 2) if len(oos) else None   # bps/side
            net2 = metrics(oos - 2 * HEAD_COST_BPS / 1e4, stop_ref=sl)
            results[sym][name] = {"params": {"stop": sl, "tp": tp, "trail": tr, "macd_exit": macd_x},
                                  "oos_n": g["n"], "win_pct": g["win_pct"],
                                  "gross_tot_pct": g["total_ret_pct"], "breakeven_bps_side": be,
                                  "net2_tot_pct": net2["total_ret_pct"], "net2_sharpe": net2["sharpe"],
                                  "net2_maxdd_pct": net2["max_dd_pct"]}
            print(f"  {name:<28}{g['n']:>4}{str(g['win_pct']):>6}{str(g['total_ret_pct']):>10}"
                  f"{str(be):>12}{str(net2['total_ret_pct']):>9}{str(net2['sharpe']):>10}"
                  f"{str(net2['max_dd_pct']):>8}")

    out = {"run_date": datetime.datetime.now().isoformat(), "feed": feed,
           "entry": {"signal": "MACD-hist crossup", "rsi_low": RSI_LOW, "rsi_high": RSI_HIGH,
                     "min_rel_vol": MIN_REL_VOL},
           "head_cost_bps_side": HEAD_COST_BPS, "results": results}
    (ROOT / "research" / "backtest" / "exit_logic_results.json").write_text(
        json.dumps(out, indent=2), encoding="utf-8")
    print("\n  Results saved -> research/backtest/exit_logic_results.json")
    print("  Read: breakevenBp = slippage/side at which the variant nets zero. Higher = more cost headroom.")
    print("  Live SPY/QQQ spread ~1-2 bps; a viable exit wants breakeven comfortably ABOVE that.\n")


if __name__ == "__main__":
    main()
