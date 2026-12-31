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


class PreconditionChanged(ValueError):
    """The command file has not been written and no broker call is possible."""


PENDING_TYPES = ("buy_stop", "sell_stop", "buy_limit", "sell_limit")


def check_gtc(frame, snapshot, order):
    """Validate the explicit long-lived policy before any mailbox handoff."""
    action = frame["payload"]
    if "gtc" not in action:
        return False
    if (action["gtc"] is not True or snapshot.get("pending_gtc_v1") is not True
            or action.get("pending_until") is not None or action.get("expected_expiration") is not None
            or frame.get("opening_guard") is not None):
        raise PreconditionChanged("GTC unavailable or conflicting execution policy")
    if action["action"] == "open":
        if action.get("order_type") not in PENDING_TYPES or action.get("ticket") is not None:
            raise PreconditionChanged("GTC requires a pending order")
    elif (action["action"] != "modify" or not order or order.get("status") != "pending"
          or order.get("order_type") not in PENDING_TYPES or order.get("gtc") is not True
          or order.get("expiration") is not None or not action.get("price")
          or any(action.get(k) is not None for k in ("order_type", "lots", "sl", "tp"))):
        raise PreconditionChanged("GTC pending ticket or expiration changed")
    return True


class FileTerminal:
    def __init__(self, directory, identity):
        self.root = Path(directory)
        self.identity = identity
        if not self.root.is_dir():
            raise ValueError("Select an existing isolated demo terminal MWBridge directory")
        # OS releases this lifetime lock on crash; a second agent cannot rewrite
        # the same terminal lease or command file while the old process lives.
        self.lock = (self.root / "agent.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                self.lock.seek(0)
                if not self.lock.read(1):
                    self.lock.write(b"0")
                    self.lock.flush()
                self.lock.seek(0)
                msvcrt.locking(self.lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            raise ValueError("Another bridge agent owns this terminal directory") from None

    def lease(self, generation):
        atomic(self.root / "session.tsv", f"{generation}\t{int(time.time()) + 15}\n")

    def snapshot(self):
        path = self.root / "snapshot.json"
        if time.time() - path.stat().st_mtime > 15:
            raise OSError("EA snapshot is stale")
        snap = json.loads(path.read_text(encoding="utf-8-sig"))
        if snap["identity"] != self.identity or snap["identity"]["environment"] not in {"demo", "live"}:
            raise ValueError("MT4 terminal identity mismatch")
        if snap.get("opening_tapes"):
            snap["opening_agent_v2"] = True
        snap["agent_build"] = "rolling-3"
        snap["file_pending_gtc_v1"] = True
        snap["file_ticket_identity_v1"] = True
        return snap

    def query(self, command_id):
        path = self.root / (command_id + ".result.json")
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else None

    def execute(self, frame):
        snap = self.snapshot()
        if frame["identity"] != self.identity:
            raise ValueError("Bound identity mismatch")
        if not snap.get("ticket_identity_v1") or not snap.get("pending_fill_identity_v1"):
            raise PreconditionChanged("Terminal upgrade required for order identity")
        action = frame["payload"]
        order = next((o for o in snap["orders"] if o["ticket"] == action.get("ticket")), {})
        gtc = check_gtc(frame, snap, order)
        if action["action"] != "open":
            from .journal import digest
            keys = ("ticket", "symbol", "order_type", "lots", "open_price", "sl", "tp", "status")
            if not order or digest({"opened":order.get("open_time") or order["broker_time"], **{k: order[k] for k in keys}}) != action.get("expected_order_hash"):
                raise PreconditionChanged("Terminal order changed after backend dispatch; do not execute")
        protocol = "mw-mt4-live-v1" if self.identity["environment"] == "live" else "mw-mt4-v1"
        fields = [protocol, frame["command_id"], frame["intent_hash"], frame["generation"],
                  frame["expires_at"] // 1000, self.identity["broker"], self.identity["server"],
                  self.identity["login"], self.identity["terminal_id"], action["action"], action["symbol"],
                  action.get("order_type", ""), action.get("lots", ""), action.get("price", ""),
                  action.get("sl", ""), action.get("tp", ""), action.get("ticket", ""),
                  order.get("lots", ""), order.get("open_price", ""), order.get("sl", ""), order.get("tp", ""),
                  action["max_spread"], action["max_deviation"], action["rule_version"], action["max_loss_usd"],
                  frame["max_account_risk_usd"], action.get("protection_policy", "bounded_risk_v1")]
        if action["action"] != "open":
            if not snap.get("ticket_identity_v1") or not order.get("open_time"):
                raise PreconditionChanged("Terminal upgrade required for ticket identity")
            fields.extend([order["open_time"], order["order_type"]])
            if expected := action.get("expected_expiration"):
                if (not snap.get("pending_modify_expiry_v1") or action["action"] != "modify"
                        or order["status"] != "pending" or order.get("expiration") != expected):
                    raise PreconditionChanged("Pending expiry or terminal capability changed")
                fields.append(expected)
        elif action.get("pending_until"):
            capability = "pending_expiry_v1" if action["order_type"] == "sell_stop" else "split_pending_expiry_v1"
            if not snap.get(capability) or not snap.get("pending_expiry_receipt_v1"):
                raise ValueError("Terminal does not support verified native deadlines")
            fields.append(action["pending_until"] // 1000)
        if gtc:
            # Dedicated header and width keep a truncated record out of the legacy path.
            fields[0] += "-gtc"
            if action["action"] == "open":
                fields.extend(["-", action["order_type"]])
            fields.extend([0, "GTC"])
        if guard := frame.get("opening_guard"):
            tape = snap.get("opening_tapes", {}).get(action["symbol"])
            if (action["action"] != "open" or not tape or guard["epoch"] != tape["epoch"]
                    or guard["cursor"] > tape["sequence"]
                    or (guard["branch"] == "market" and not tape.get("bounded_market"))):
                raise PreconditionChanged("Opening evidence unavailable")
            if len(fields) == 27:
                fields.append(0)
            fields.extend([guard["epoch"], guard["cursor"], guard["branch"], guard["price"],
                           guard["limit"], guard.get("boundary") or "0"])
        values = [str(v) for v in fields]
        if any(any(c in v for c in "\t\r\n") for v in values):
            raise ValueError("Invalid terminal protocol delimiter")
        atomic(self.root / "command.tsv", "\t".join(values) + "\n")
        return self.query(frame["command_id"])


def broker_sessions(terminal, at):
    """Optional, independently refreshed metadata must never interrupt order receipts."""
    try:
        path = terminal.root / "sessions.json"
        if path.stat().st_size > 32768:
            return None
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if (data["identity"] == terminal.identity and type(data["observed_at"]) is int
                and 0 <= at - data["observed_at"] <= 7200000):
            return {"observed_at": data["observed_at"], "symbols": data["symbols"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    return None
