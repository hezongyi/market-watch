"""Demo partial-close reconciliation from explicit terminal records.

The CLI is read-only by default; bridge result queries can apply verified recovery.
--apply upgrades one durable unknown result for the same
UUID; it never submits a command or calls a broker. Unproven relationships stay
unknown. Order comments and similar-looking tickets are not linkage evidence.
"""

import argparse
import json
import re
import sqlite3
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from .files import atomic
from .journal import digest

D = Decimal
RELATION = re.compile(
    r"'(?P<login>\d+)': remainder of order #(?P<old>\d+) was opened : "
    r"#(?P<new>\d+) (?P<side>buy|sell) (?P<lots>\d+(?:\.\d+)?) "
    r"(?P<symbol>[A-Z]+) at (?P<price>\d+(?:\.\d+)?) "
    r"sl: (?P<sl>\d+(?:\.\d+)?) tp: (?P<tp>\d+(?:\.\d+)?)"
)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def proposal(config, installation, command_id, *, at=None):
    """Return verified receipt and paths; reads journal with SQLite mode=ro."""
    require(str(UUID(command_id)) == command_id, "Canonical command UUID required")
    at = int(time.time() * 1000) if at is None else at
    installation = Path(installation).resolve()
    root = Path(config["terminal_files"]).resolve()
    require(root == installation / "MQL4" / "Files" / "MWBridge", "Isolated terminal directory mismatch")
    identity = config["identity"]
    require(identity["environment"] in {"demo", "live"} and identity["currency"] in {"USD", "CHF"}, "Exact MT4 binding required")
    journal = Path(config["journal_path"]).resolve()
    require(journal.is_relative_to(installation), "Journal must belong to isolated installation")
    with sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True) as db:
        row = db.execute("SELECT hash,frame,result FROM commands WHERE id=?", (command_id,)).fetchone()
    require(row is not None, "Command absent from durable journal")
    frame = json.loads(row[1])
    payload = frame["payload"]
    fingerprint = digest(payload)
    require(row[0] == frame["intent_hash"] == fingerprint, "Durable intent hash mismatch")
    require(frame["command_id"] == command_id and frame["identity"] == identity, "Command identity mismatch")
    require(payload["action"] == "close" and payload.get("ticket"), "Only an existing-ticket close can reconcile")
    require((root / (command_id + ".executing")).read_text(encoding="utf-8-sig").strip() == fingerprint,
            "Durable EA execution hash mismatch")
    result_path = root / (command_id + ".result.json")
    original_text = result_path.read_text(encoding="utf-8-sig")
    old_result = json.loads(original_text)
    require(old_result["command_id"] == command_id and old_result["state"] == "unknown" and
            old_result["evidence"]["intent_hash"] == fingerprint, "Only this UUID's unknown result can be upgraded")
    snapshot_path = root / "snapshot.json"
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8-sig"))
    require(snapshot["identity"] == identity, "Current terminal identity mismatch")
    require(snapshot["complete"] and snapshot["ea_online"] and snapshot["broker_online"], "Complete online broker facts required")
    require(0 <= at - snapshot["captured_at"] <= 15000 and
            0 <= at / 1000 - snapshot_path.stat().st_mtime <= 15, "Fresh broker snapshot required")
    ticket = payload["ticket"]
    require(not any(o["ticket"] == ticket for o in snapshot["orders"]), "Original ticket is still active")
    records = []
    for log in sorted((installation / "logs").glob("*.log")):
        if not re.fullmatch(r"\d{8}", log.stem):
            continue
        # MT4 journal timestamps use the Windows host's local timezone.
        try:
            day = datetime.strptime(log.stem, "%Y%m%d").timestamp() * 1000
        except ValueError:
            continue
        if not day - 86400000 <= frame["expires_at"] <= day + 2 * 86400000:
            continue
        raw = log.read_bytes()
        # Some MT4 installations write ANSI logs using Windows' local codepage.
        # The structured remainder record is ASCII; non-ASCII text cannot match
        # RELATION and is ignored rather than guessing the host's ANSI encoding.
        text = raw.decode("utf-16") if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else raw.decode("ascii", errors="replace")
        for line in text.splitlines():
            parts = line.split("\t", 2)
            if len(parts) != 3:
                continue
            match = RELATION.fullmatch(parts[2])
            if not match or match["login"] != identity["login"] or match["old"] != ticket:
                continue
            observed = datetime.strptime(log.stem + " " + parts[1], "%Y%m%d %H:%M:%S.%f").timestamp() * 1000
            if not frame["expires_at"] - 30000 <= observed <= frame["expires_at"] + 15000:
                continue
            record = match.groupdict()
            record.pop("login")
            records.append((record, int(observed), digest(line)))
    require(len(records) == 1, "One explicit broker remainder record in this command window required")
    relation, observed, record_hash = records[0]
    remaining = next((o for o in snapshot["orders"] if o["ticket"] == relation["new"]), None)
    require(remaining is not None and remaining["status"] == "position", "Explicit remainder ticket is not live")
    require(relation["side"] == remaining["order_type"] and relation["symbol"] == payload["symbol"] == remaining["symbol"],
            "Remainder symbol/direction mismatch")
    for log_key, order_key in (("lots", "lots"), ("price", "open_price"), ("sl", "sl"), ("tp", "tp")):
        require(D(relation[log_key]) == D(remaining[order_key]), "Remainder differs from explicit broker record")
    histories = [o for o in snapshot["history"] if o["ticket"] == ticket and o["status"] == "closed" and
                 o["symbol"] == remaining["symbol"] and o["order_type"] == remaining["order_type"] and
                 D(o["lots"]) == D(payload["lots"]) and
                 all(D(o[k]) == D(remaining[k]) for k in ("open_price", "sl", "tp"))]
    require(len(histories) == 1, "Exact closed-share broker history required")
    closed = histories[0]
    original = {k: closed[k] for k in ("ticket", "symbol", "order_type", "lots", "open_price", "sl", "tp", "status")}
    original.update(lots=format(D(closed["lots"]) + D(remaining["lots"]), ".10f"), status="position")
    # Price/quantity strings in the EA use ten decimal places. This reconstructs
    # the original snapshot hash, proving conservation and original protection.
    if payload.get("expected_identity"):
        original["opened"] = closed.get("open_time")
    require(digest(original) == payload["expected_order_hash"], "Original quantity/protection hash mismatch")
    receipt = {"command_id": command_id, "state": "succeeded", "evidence": {
        "intent_hash": fingerprint, "broker_verified": True, "journal_recovered": True,
        "reason": "partial close verified by explicit broker remainder record and history",
        "order": closed, "closed_lots": payload["lots"], "remaining_ticket": remaining["ticket"],
        "remaining_order": remaining, "broker_linkage": {"method": "mt4_terminal_remainder_log_v1",
            "original_ticket": ticket, "remaining_ticket": remaining["ticket"],
            "record_sha256": record_hash, "observed_at": observed}}}
    return receipt, result_path, original_text


def apply_proposal(receipt, target, before):
    # Keep the original unknown receipt. Recheck the target before replacing;
    # this path does not delete or rewrite the execution journal.
    require(target.read_text(encoding="utf-8-sig") == before, "Result changed during reconciliation")
    backup = target.with_suffix(target.suffix + ".before-reconcile")
    try:
        with backup.open("x", encoding="utf-8") as saved:
            saved.write(before)
            saved.flush()
            import os
            os.fsync(saved.fileno())
    except FileExistsError:
        # A crash after the backup commit but before the atomic result replace
        # must resume safely. Never overwrite a different prior receipt.
        require(backup.read_text(encoding="utf-8") == before, "Unknown backup differs from current receipt")
    atomic(target, json.dumps(receipt))


def recover(config, command_id):
    """Only upgrade a proven partial close; missing evidence leaves unknown."""
    try:
        installation = Path(config["terminal_files"]).resolve().parents[2]
        receipt, target, before = proposal(config, installation, command_id)
        apply_proposal(receipt, target, before)
        return receipt
    except (ValueError, OSError, sqlite3.Error, IndexError):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--installation-root", required=True)
    parser.add_argument("--command-id", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding="utf-8-sig"))
    receipt, target, before = proposal(config, args.installation_root, args.command_id)
    if args.apply:
        apply_proposal(receipt, target, before)
    print(json.dumps({"command_id": args.command_id, "applied": args.apply,
        "closed_lots": receipt["evidence"]["closed_lots"],
        "remaining_ticket": receipt["evidence"]["remaining_ticket"],
        "evidence": receipt["evidence"]["broker_linkage"]}))


if __name__ == "__main__":
    main()
