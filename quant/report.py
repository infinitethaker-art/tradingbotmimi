"""Build ``docs/index.html`` and the README figure from saved results.

Every figure in the prose is read from ``results/study.json``. The conclusions are
written by hand, so the build stops if the verdicts no longer match them.
"""
from __future__ import annotations

import json
from html import escape
from pathlib import Path
from string import Template

import pandas as pd

from quant import data, forward, spec

DOCS = data.ROOT / "docs"
WRITTEN_FOR = {"H1": False, "H2": False, "H3": True, "H4": True, "H5": False, "H6": False}
LABELS = {"primary": "Trend rule", "control": "Same portfolio, no rule", "60/40": "60/40", "SPY": "S&P 500"}
ROWS = {"primary": "Trend rule", "control": "Same portfolio, no rule",
        "matched": "Same portfolio, cut to equal risk", "60/40": "60/40", "SPY": "S&P 500"}
SIGNAL_NAMES = {"tsmom_3m": "3-month trend", "tsmom_6m": "6-month trend", "tsmom_12m": "12-month trend",
                "tsmom_blend": "Blend of three", "sma_10m": "10-month average"}


def pct(value: float, digits: int = 1) -> str:
    return f"{value * 100:.{digits}f}%".replace("-", "−")


def num(value: float, digits: int = 2) -> str:
    return f"{value:.{digits}f}".replace("-", "−")


def table(header: list[str], rows: list[list[str]], caption: str) -> str:
    head = "".join(f"<th scope=col>{escape(h)}</th>" for h in header)
    body = "".join("<tr><th scope=row>" + escape(r[0]) + "</th>"
                   + "".join(f"<td>{escape(c)}</td>" for c in r[1:]) + "</tr>" for r in rows)
    return (f"<div class=scroll><table><caption>{escape(caption)}</caption>"
            f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>")


def performance(r: dict, period: str, caption: str) -> str:
    rows = []
    for key, label in ROWS.items():
        s = r["strategies"][key][period]
        rows.append([label, pct(s["cagr"]), pct(s["volatility"]), num(s["sharpe"]),
                     pct(s["max_drawdown"]), pct(s["worst_month"])])
    return table(["", "Return a year", "Volatility", "Sharpe", "Worst loss", "Worst month"], rows, caption)


def scoreboard(r: dict) -> str:
    t, s = r["tests"], r["strategies"]
    post, gap = t["primary_sharpe_post"], t["versus_control_post"]
    cut = 1 - s["primary"]["full"]["max_drawdown"] / s["control"]["full"]["max_drawdown"]
    evidence = {
        "H1": ("Beat cash after publication",
               f"Sharpe {num(post['estimate'])}, interval {num(post['low'])} to {num(post['high'])}"),
        "H2": ("Beat the same portfolio without the rule",
               f"Gap {num(gap['estimate'])}, interval {num(gap['low'])} to {num(gap['high'])}"),
        "H3": ("Cut the worst loss by at least a quarter", f"Cut by {pct(cut, 0)}"),
        "H4": ("Survive a correction for 20 attempts",
               f"Deflated Sharpe probability {num(t['deflated_sharpe']['probability'])}, needs 0.95"),
        "H5": ("Choice of variant not overfit",
               f"Overfitting probability {pct(t['overfitting']['pbo'], 0)}, needs under 50%"),
        "H6": ("Any of the 20 variants beats the control",
               f"Hansen SPA p-value {num(t['superior_ability']['p_value'])}, needs under 0.05"),
    }
    rows = [[claim, "Passed" if r["verdicts"][key] else "Failed", detail]
            for key, (claim, detail) in evidence.items()]
    return table(["Claim, fixed in advance", "Result", "Evidence"], rows, "The six tests")


def forward_section() -> str:
    entries = forward.read()
    if not entries:
        return "<p>The forward record has not started.</p>"
    last = entries[-1]
    rows = [[LABELS[k], f"${last['books'][k]['nav']:,.0f}",
             pct(last["books"][k]["nav"] / forward.START_NAV - 1, 2),
             pct(sum(last["books"][k]["weights"].values()), 0)] for k in forward.books()]
    status = json.loads(forward.LEDGER.with_name("status.json").read_text(encoding="utf-8"))
    restated = ", ".join(f"{LABELS[k]} ${status['restated_nav'][k]:,.0f}" for k in forward.books())
    decisions = [e["decision"] for e in entries if e["decision"]]
    sessions = "1 session" if len(entries) == 1 else f"{len(entries)} sessions"
    late = decisions.count("late")
    return (table(["", "Value", "Since start", "In ETFs"], rows, f"Position at the {last['date']} close")
            + f"<p>{sessions} recorded since {entries[0]['date']}, {len(decisions)} "
            f"rebalancing decision{'s' if len(decisions) != 1 else ''}, {late} recorded late. "
            f"Vendors sometimes add dividends late. On prices as they stood on {status['as_of']}, the values "
            f"would be: {restated}.</p>")


def readme_figure(curves: pd.DataFrame) -> str:
    """Drawdown of the rule against its control, as a standalone SVG."""
    width, height, left, right, top, bottom = 900, 380, 56, 20, 66, 34
    floor = -0.22
    n = len(curves)

    def x(i: int) -> float:
        return left + (width - left - right) * i / (n - 1)

    def y(v: float) -> float:
        return top + (height - top - bottom) * v / floor

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" role="img" '
             'aria-label="Drawdown of the trend rule and of the same portfolio without it" '
             'font-family="system-ui,-apple-system,Segoe UI,sans-serif" font-size="13">',
             f'<rect width="{width}" height="{height}" fill="#fff"/>',
             '<text x="16" y="26" font-size="17" font-weight="600" fill="#191919">'
             'Fall from the previous peak, 2007 to 2026</text>']
    for k, (key, colour) in enumerate((("primary", "#257de0"), ("control", "#f47230"))):
        at = 16 + k * 130
        parts.append(f'<line x1="{at}" x2="{at + 18}" y1="45" y2="45" stroke="{colour}" stroke-width="2"/>'
                     f'<text x="{at + 24}" y="49" fill="#666">{LABELS[key]}</text>')
    for tick in (0, -0.05, -0.10, -0.15, -0.20):
        parts.append(f'<line x1="{left}" x2="{width - right}" y1="{y(tick):.1f}" y2="{y(tick):.1f}" '
                     f'stroke="{"#c2c2c2" if tick == 0 else "#e7e7e7"}"/>'
                     f'<text x="{left - 8}" y="{y(tick) + 4:.1f}" text-anchor="end" fill="#666">'
                     f'{pct(tick, 0)}</text>')
    for i, month in enumerate(curves.index):
        if month.endswith("-01") and int(month[:4]) % 4 == 0:
            parts.append(f'<text x="{x(i):.1f}" y="{height - 12}" text-anchor="middle" fill="#666">'
                         f'{month[:4]}</text>')
    for key, colour in (("control", "#f47230"), ("primary", "#257de0")):
        points = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(curves[f"drawdown:{key}"]))
        parts.append(f'<polyline points="{points}" fill="none" stroke="{colour}" stroke-width="2" '
                     'stroke-linejoin="round"/>')
    return "".join(parts) + "</svg>\n"


def cross_text(cross: dict | None) -> str:
    if not cross:
        return "The second data source was not available for this run."
    second, first = cross["alpaca"], cross["yahoo"]
    return (f"On a second vendor's prices, from {second['first'][:4]}, the rule's Sharpe ratio is "
            f"{num(second['primary'])}, against {num(first['primary'])} on the first vendor's.")


def page(r: dict, curves: pd.DataFrame) -> str:
    if r["verdicts"] != WRITTEN_FOR:
        raise RuntimeError("Verdicts changed: rewrite the conclusions in quant/template.html first")
    t, s, w = r["tests"], r["strategies"], r["walk_forward"]
    worst = {k: s[k]["full"]["max_drawdown"] for k in ("primary", "control", "matched")}
    episode = r["control_worst_fall"]
    ranks = {period: 1 + sum(v[period]["sharpe"] > s["primary"][period]["sharpe"]
                             for v in r["variants"].values()) for period in ("full", "post_publication")}
    if ranks["full"] != 1 or not 0.3 < episode["share_from_lower_risk"] < 0.6:
        raise RuntimeError("Results changed: rewrite the text in quant/template.html first")
    gap, passive = t["versus_control_post"], r["attribution"]["passive_assets"]
    variants = []
    for name, row in r["variants"].items():
        signal, sizing, calendar = name.split("|")
        variants.append({"label": f"{SIGNAL_NAMES[signal]}, {'equal' if sizing == 'equal' else 'risk'} "
                                  f"weights, {calendar}",
                         "full": row["full"]["sharpe"], "post": row["post_publication"]["sharpe"],
                         "primary": name == spec.PRIMARY.name})
    intervals = [{"label": "Rule against control, after publication", **gap},
                 {"label": "Rule against control, full sample", **t["versus_control_full"]},
                 {"label": "Rule against 60/40, after publication", **t["versus_60_40_post"]}]
    payload = {"months": list(curves.index),
               "series": {k: {"wealth": curves[f"wealth:{k}"].round(4).tolist(),
                              "drawdown": curves[f"drawdown:{k}"].round(4).tolist()} for k in LABELS},
               "labels": LABELS, "variants": sorted(variants, key=lambda v: -v["full"]),
               "control": s["control"]["full"]["sharpe"], "controlPost":
               s["control"]["post_publication"]["sharpe"], "intervals": intervals}
    stress = table(["", *ROWS.values()],
                   [[name, *(pct(r["stress"][name][k]) for k in ROWS)] for name in spec.STRESS_WINDOWS],
                   "Total return over six fixed windows")
    grid = [f"{bps:g}" for bps in spec.COST_GRID_BPS]
    costs = table(["Cost per side", *(f"{bps} bps" for bps in grid)],
                  [[LABELS[k], *(num(r["costs"][bps][k]) for bps in grid)] for k in ("primary", "control")],
                  "Full-sample Sharpe ratio by trading cost")
    values = {
        "first": r["sample"]["first"], "last": r["sample"]["last"],
        "dd_rule": pct(s["primary"]["full"]["max_drawdown"]),
        "dd_control": pct(worst["control"]), "dd_matched": pct(worst["matched"]),
        "fall_peak": episode["peak"], "fall_trough": episode["trough"],
        "fall_rule": pct(episode["returns"]["primary"]), "fall_control": pct(episode["returns"]["control"]),
        "fall_matched": pct(episode["returns"]["matched"]),
        "fall_share": pct(episode["share_from_lower_risk"], 0), "rank_post": str(ranks["post_publication"]),
        "dsr_control": num(t["control_deflated_sharpe"]),
        "track_post": f"{t['min_track_record_years_post']:.0f}",
        "sr_rule": num(s["primary"]["post_publication"]["sharpe"]),
        "sr_control": num(s["control"]["post_publication"]["sharpe"]),
        "gap": num(gap["estimate"]), "gap_low": num(gap["low"]), "gap_high": num(gap["high"]),
        "ret_rule": pct(s["primary"]["full"]["cagr"]), "ret_control": pct(s["control"]["full"]["cagr"]),
        "ret_spy": pct(s["SPY"]["full"]["cagr"]),
        "pbo": pct(t["overfitting"]["pbo"], 0), "splits": f"{t['overfitting']['splits']:,}",
        "corr": num(r["variant_correlation"]), "tstat": num(t["t_statistic"]),
        "hurdle": num(t["deflated_sharpe"]["hurdle_annual"]),
        "wf": num(w["sharpe"]), "wf_fixed": num(w["primary_same_days"]),
        "wf_control": num(w["control_same_days"]),
        "r2": pct(passive["r2"], 0), "alpha": pct(passive["beta"]["alpha"], 2),
        "alpha_t": num(passive["t"]["alpha"]),
        "exposure": pct(s["primary"]["average_exposure"], 0),
        "cross": cross_text(r.get("cross_check")),
        "sha": r["sample"]["input_sha256"][:16], "code": r["sample"]["code"],
        "scoreboard": scoreboard(r), "stress": stress, "costs": costs, "forward": forward_section(),
        "perf_full": performance(r, "full", f"Full sample, {r['sample']['first']} to {r['sample']['last']}"),
        "perf_post": performance(r, "post_publication", "After publication, June 2012 onwards"),
        "payload": json.dumps(payload, separators=(",", ":")).replace("</", "<\\/"),
    }
    template = Template((Path(__file__).parent / "template.html").read_text(encoding="utf-8"))
    return template.substitute(values)


def build(folder: Path = DOCS) -> list[Path]:
    results = json.loads((data.ROOT / "results" / "study.json").read_text(encoding="utf-8"))
    curves = pd.read_csv(data.ROOT / "results" / "curves.csv", index_col="month")
    written = []
    for name, text in (("index.html", page(results, curves)), ("drawdown.svg", readme_figure(curves)),
                       (".nojekyll", "")):
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
        written.append(folder / name)
    return written
