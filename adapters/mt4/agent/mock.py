"""Persistent synthetic broker adapter. Never imports or connects to MT4."""

import json
import sqlite3
import time
from decimal import Decimal

from .files import check_gtc
from .journal import canonical, digest


class MockTerminal:
    def __init__(self, path, snapshot, *, preserve_ticket=False, broker_time="mock-native"):
        self.broker_time = broker_time
        self.preserve_ticket = preserve_ticket
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS facts (key TEXT PRIMARY KEY, body TEXT NOT NULL)")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO facts VALUES ('snapshot',?)", (canonical(snapshot),))

    def now_ms(self):
        return int(time.time() * 1000)

    def snapshot(self):
        snap = json.loads(self.db.execute("SELECT body FROM facts WHERE key='snapshot'").fetchone()[0])
        at = int(time.time() * 1000)
        snap["captured_at"] = at
        for quote in snap["quotes"].values():
            quote["observed_at"] = at
        if snap.get("usd_chf_quote"):
            snap["usd_chf_quote"]["observed_at"] = at
        return snap

    def query(self, command_id):
        row = self.db.execute("SELECT body FROM facts WHERE key=?", (command_id,)).fetchone()
        return json.loads(row[0])["receipt"] if row else None

    def execute(self, frame):
        with self.db:
            old = self.db.execute("SELECT body FROM facts WHERE key=?", (frame["command_id"],)).fetchone()
            if old:
                fact = json.loads(old[0])
                if fact["hash"] != frame["intent_hash"]:
                    raise ValueError("Broker command ID conflict")
                return fact["receipt"]
            snap = self.snapshot()
            if snap["identity"] != frame["identity"] or snap["identity"]["environment"] != "demo":
                raise ValueError("Mock identity mismatch")
            if frame["expires_at"] < self.now_ms():
                raise ValueError("Expired command")
            payload = frame["payload"]
            target = next((o for o in snap["orders"] if o["ticket"] == payload.get("ticket")), None)
            gtc = check_gtc(frame, snap, target)
            relation = {}
            if payload["action"] == "open":
                # Use the full execution UUID as a synthetic ticket; no short wrapping IDs.
                target = {"ticket": frame["command_id"], "symbol": payload["symbol"], "order_type": payload["order_type"],
                          "comment": "MW:" + frame["command_id"][:20], "open_time": self.broker_time,
                          "lots": payload["lots"], "open_price": payload["price"], "sl": payload["sl"],
                          "tp": payload.get("tp", "0"), "broker_time": self.broker_time, "commission": "0",
                          "swap": "0", "profit": "0", "status": "position" if payload["order_type"] in {"buy", "sell"} else "pending"}
                if gtc:
                    target["gtc"] = True
                if payload.get("pending_until"):
                    target["expiration"] = int(payload["pending_until"]) // 1000 * 1000
                snap["orders"].append(target)
            elif not target:
                raise ValueError("Ticket conflict")
            elif payload["action"] == "modify":
                for source, dest in (("price", "open_price"), ("sl", "sl"), ("tp", "tp")):
                    if source in payload:
                        target[dest] = payload[source]
            elif payload["action"] == "cancel":
                if target["status"] != "pending":
                    raise ValueError("Pending order already filled")
                snap["orders"].remove(target)
                target["status"] = "cancelled"
                target.pop("gtc", None)
                snap["history"].append(dict(target))
            elif payload["action"] == "close":
                if target["status"] != "position":
                    raise ValueError("Not a position")
                amount = Decimal(payload["lots"])
                left = Decimal(target["lots"]) - amount
                if left < 0:
                    raise ValueError("Over-close")
                closed = {**target, "lots": str(amount), "status": "closed"}
                snap["history"].append(closed)
                snap["orders"].remove(target)
                if left:
                    remaining = {**target, "lots": str(left), "ticket": target["ticket"] if self.preserve_ticket else frame["command_id"] + ".remainder"}
                    snap["orders"].append(remaining)
                    relation = {"previous_ticket": target["ticket"], "remaining_ticket": remaining["ticket"],
                                "remaining_order": remaining, "closed_lots": str(amount)}
                target = closed
            receipt = {"command_id": frame["command_id"], "state": "succeeded",
                       "evidence": {"broker_verified": True, "journal_recovered": True,
                                    "intent_hash": digest(payload), "order": dict(target), **relation}}
            self.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
            self.db.execute("INSERT INTO facts VALUES (?,?)", (frame["command_id"], canonical({"hash": frame["intent_hash"], "receipt": receipt})))
            return receipt

    def close(self):
        self.db.close()
