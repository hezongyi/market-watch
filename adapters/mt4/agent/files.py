"""Atomic terminal file handoff, distinct from the original DWX command queue."""

import json
import os
import time
from pathlib import Path


def atomic(path, text):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="") as target:
        target.write(text)
        target.flush()
        os.fsync(target.fileno())
    os.replace(temporary, path)


class FileTerminal:
    def __init__(self, directory, identity):
        self.root = Path(directory)
        self.identity = identity
        if not self.root.is_dir():
            raise ValueError("Select an existing isolated demo terminal MWBridge directory")

    def lease(self, generation):
        atomic(self.root / "session.tsv", f"{generation}\t{int(time.time()) + 15}\n")

    def snapshot(self):
        path = self.root / "snapshot.json"
        if time.time() - path.stat().st_mtime > 15:
            raise ValueError("EA snapshot is stale")
        snap = json.loads(path.read_text(encoding="utf-8-sig"))
        if snap["identity"] != self.identity or snap["identity"]["environment"] != "demo":
            raise ValueError("Demo terminal identity mismatch")
        return snap

    def query(self, command_id):
        path = self.root / (command_id + ".result.json")
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else None

    def execute(self, frame):
        snap = self.snapshot()
        if frame["identity"] != self.identity:
            raise ValueError("Bound identity mismatch")
        action = frame["payload"]
        order = next((o for o in snap["orders"] if o["ticket"] == action.get("ticket")), {})
        fields = ["mw-mt4-v1", frame["command_id"], frame["intent_hash"], frame["generation"],
                  frame["expires_at"] // 1000, self.identity["broker"], self.identity["server"],
                  self.identity["login"], self.identity["terminal_id"], action["action"], action["symbol"],
                  action.get("order_type", ""), action.get("lots", ""), action.get("price", ""),
                  action.get("sl", ""), action.get("tp", ""), action.get("ticket", ""),
                  order.get("lots", ""), order.get("open_price", ""), order.get("sl", ""), order.get("tp", ""),
                  action["max_spread"], action["max_deviation"], action["rule_version"], action["max_loss_usd"]]
        values = [str(v) for v in fields]
        if any(any(c in v for c in "\t\r\n") for v in values):
            raise ValueError("Invalid terminal protocol delimiter")
        atomic(self.root / "command.tsv", "\t".join(values) + "\n")
        return self.query(frame["command_id"])
