"""Read-only, credential-free local bridge diagnostics; never takes the agent lock."""

import argparse
import json
import sqlite3
import time
from pathlib import Path


def inspect(config, *, at=None):
    at = time.time() if at is None else at
    root = Path(config["terminal_files"])
    report = {"sampled_at": int(at * 1000), "demo_binding": config["identity"].get("environment") == "demo",
              "currency": config["identity"].get("currency"), "snapshot": {}, "journal": {}}
    if report["currency"] not in {"USD", "CHF"}:
        report["currency"] = "unsupported"
    path = root / "snapshot.json"
    try:
        snap = json.loads(path.read_text(encoding="utf-8-sig"))
        age = at - path.stat().st_mtime
        report["snapshot"] = {
            "identity_matches": snap.get("identity") == config["identity"],
            "file_age_seconds": round(age, 3), "fresh_file": 0 <= age <= 15,
            "sequence": snap.get("sequence"), "ea_online": bool(snap.get("ea_online")),
            "broker_online": bool(snap.get("broker_online")),
            "trading_allowed": bool(snap.get("trading_allowed")), "complete": bool(snap.get("complete")),
            "orders": len(snap.get("orders", [])), "history_rows": len(snap.get("history", [])),
            "history_truncated": bool(snap.get("history_truncated")),
            "quote_fresh": {symbol: 0 <= at * 1000 - q.get("observed_at", 0) <= 15000
                            for symbol, q in snap.get("quotes", {}).items()
                            if symbol in {"EURUSD", "XAUUSD", "USDCAD"}},
            "fx_fresh": 0 <= at * 1000 - (snap.get("usd_chf_quote") or {}).get("observed_at", 0) <= 15000,
        }
    except (OSError, ValueError, KeyError, TypeError) as error:
        report["snapshot"] = {"error": type(error).__name__}
    journal = Path(config["journal_path"])
    report["journal"]["exists"] = journal.is_file()
    if journal.is_file():
        try:
            # URI read-only prevents creating a journal or changing its schema/pragmas.
            with sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True) as db:
                results = [json.loads(row[0]) if row[0] else None for row in db.execute("SELECT result FROM commands")]
            unresolved = sum(not result or result.get("state") not in {"succeeded", "rejected", "expired"}
                             for result in results)
            report["journal"].update(commands=len(results), awaiting_result=unresolved)
        except (sqlite3.Error, ValueError, TypeError) as error:
            report["journal"]["error"] = type(error).__name__
    report["ea_journal"] = {"executing_files": len(list(root.glob("*.executing"))),
                            "result_files": len(list(root.glob("*.result.json"))),
                            "lock_file_exists": (root / "agent.lock").exists()}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = inspect(json.loads(args.config.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({"error": type(error).__name__, "message": "Cannot read local bridge diagnostics"}))
        return 2
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
