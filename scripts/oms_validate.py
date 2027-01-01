"""Run the offline R6 synthetic suite without application credentials."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from alerts.simulation.sandbox import Busy, execute  # noqa: E402


def exit_code(report):
    if "error" in report or not report.get("cases"):
        return 2
    if "verdict" not in report:
        return int(any(case["issues"] for case in report["cases"]))
    if report["verdict"] == "failed":
        return 1
    return 0 if report["verdict"] == "passed" else 2


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", choices=["r6", "quick", "fault", "account"], default="r6")
    parser.add_argument("--format", choices=["json"], default="json")
    parser.add_argument("--side", choices=["buy", "sell"], default="buy")
    args = parser.parse_args()
    try:
        if args.suite == "r6":
            report = execute()
        elif args.suite == "account":
            report = execute(dict(action="joint_fixture"))
            report.update(
                suite="account", seed="five-plans-H1", scenario_version="R4", broker_version=1
            )
        else:
            report = execute(
                dict(action="fixture", fault=args.suite == "fault", buy=args.side == "buy")
            )
            report.update(
                suite=args.suite,
                seed="EURUSD-H1-" + args.side,
                scenario_version="R4",
                broker_version=1,
            )
    except (Busy, OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({"error": "isolated execution unavailable"}))
        return 2
    print(json.dumps(report, ensure_ascii=False))
    return exit_code(report)


if __name__ == "__main__":
    sys.exit(main())
