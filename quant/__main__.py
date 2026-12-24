"""Command line: ``python -m quant study | forward | report | verify``."""
from __future__ import annotations

import argparse
import json

import pandas as pd
from dotenv import load_dotenv

from quant import data, forward, report, spec, study


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quant", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("study", help="reproduce the pre-registered study")
    run.add_argument("--refresh", action="store_true", help="download inputs again")
    commands.add_parser("forward", help="record any missing sessions of the paper portfolio")
    commands.add_parser("report", help="rebuild docs/index.html and the README figure")
    commands.add_parser("verify", help="check the forward ledger's hash chain")
    options = parser.parse_args(argv)
    load_dotenv(data.ROOT / ".env")

    if options.command == "study":
        end = pd.Timestamp(spec.SAMPLE_END)
        market = data.load("yahoo", end=end, refresh=options.refresh)
        results, curves = study.compute(market, data.load_french(refresh=options.refresh))
        try:
            second = data.load("alpaca", end=end, refresh=options.refresh)
            results["cross_check"] = study.cross_check(market, second)
        except data.DataQualityError as error:
            print(f"Second data source skipped: {error}")
        study.write(results, curves)
        print(json.dumps(results["verdicts"]))
    elif options.command == "forward":
        print(json.dumps(forward.update()))
    elif options.command == "report":
        for path in report.build():
            print(path.relative_to(data.ROOT))
    else:
        print(f"{len(forward.read())} entries, chain intact")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
