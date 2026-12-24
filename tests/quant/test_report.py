import json
import re

import pandas as pd
import pytest

from quant import data, forward, report, spec, study


@pytest.fixture(scope="module")
def saved():
    results = json.loads((data.ROOT / "results" / "study.json").read_text(encoding="utf-8"))
    return results, pd.read_csv(data.ROOT / "results" / "curves.csv", index_col="month")


def test_page_is_complete_and_escaped(saved):
    html = report.page(*saved)
    assert not re.search(r"\$[a-z_]{3,}", html)
    assert not re.search(r"\bnan\b|\binf\b", html, re.I)
    payload = json.loads(re.search(r"const D=(\{.*?\});\n", html).group(1))
    assert len(payload["variants"]) == len(spec.VARIANTS)


def test_conclusions_cannot_outlive_the_evidence(saved):
    results = json.loads(json.dumps(saved[0]))
    results["verdicts"]["H2"] = True
    with pytest.raises(RuntimeError, match="Verdicts changed"):
        report.page(results, saved[1])


def test_saved_verdicts_follow_from_saved_numbers(saved):
    assert study.verdicts(saved[0]) == saved[0]["verdicts"]


def test_readme_table_matches_the_results(saved):
    readme = (data.ROOT / "README.md").read_text(encoding="utf-8")
    for key, label in report.ROWS.items():
        s = saved[0]["strategies"][key]["full"]
        row = " | ".join([label, report.pct(s["cagr"]), report.pct(s["volatility"]),
                          report.num(s["sharpe"]), report.pct(s["max_drawdown"])])
        assert f"| {row} |" in readme


def test_committed_ledger_is_intact():
    assert forward.read()[0]["books"]["primary"]["nav"] == forward.START_NAV
