"""Run the offline R6 synthetic suite without application credentials."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from alerts.simulation.sandbox import execute  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", choices=["r6"], default="r6")
    parser.add_argument("--format", choices=["json"], default="json")
    parser.parse_args()
    try:
        report = execute()
    except (OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({"error": "isolated execution unavailable"}))
        return 2
    print(json.dumps(report))
    return int(any(case["issues"] for case in report["cases"]))


if __name__ == "__main__":
    sys.exit(main())
