"""Run with python -m adapters.mt4.agent.agent --config private.json.

The file adapter verifies the identity of its separately bound MT4 terminal.
"""

import argparse
import json
import logging
import ssl
import time
from pathlib import Path
from urllib.parse import urlparse

from websockets.exceptions import ConnectionClosed, InvalidMessage, InvalidStatus
from websockets.sync.client import connect

from . import minutes
from .files import FileTerminal, PreconditionChanged, broker_sessions
from .journal import Journal
from .reconcile import recover


def poll_terminal(terminal, generation):
    """Retry only the lease and snapshot, never the command mailbox."""
    for attempt in range(4):
        stage = "lease"
        try:
            terminal.lease(generation)
            stage = "snapshot"
            return terminal.snapshot()
        except OSError as error:
            # Windows may deny replacement while MT4 has session.tsv open.
            code = getattr(error, "winerror", None)
            # Python file opens can report EACCES without a Win32 code.
            busy = code in (5, 32, 33) or (code is None and isinstance(error, PermissionError))
            if not busy or attempt == 3:
                raise
            logging.warning("bridge_mailbox_busy utc=%d stage=%s winerror=%s retry=%d",
                            time.time(), stage, code, attempt + 1)
            time.sleep(0.025 * (attempt + 1))


def run(config):
    parsed = urlparse(config["url"])
    if parsed.scheme != "wss" or parsed.username or parsed.password or parsed.query:
        raise ValueError("Use verified WSS without URL credentials/query")
    tls_context = ssl.create_default_context(cafile=config.get("ca_file"))
    terminal = FileTerminal(config["terminal_files"], config["identity"])
    journal = Journal(config["journal_path"])
    while True:
        stage = "connect"
        try:
            with connect(config["url"], ssl=tls_context,
                         additional_headers={"X-Bridge-Token": config["token"]},
                         max_size=4_000_000, open_timeout=10, close_timeout=5) as ws:
                stage = "hello"
                hello = json.loads(ws.recv(timeout=10))
                if hello.get("protocol") != "mw-mt4-v1":
                    raise ValueError("Protocol mismatch")
                generation = hello["generation"]
                sequence, synced = 0, 0.0
                recover_m1 = hello.get("recover_m1") is True and config["identity"]["environment"] == "demo"
                pending = None
                while True:
                    if time.monotonic() - synced >= 1:
                        stage = "poll"
                        snap = poll_terminal(terminal, generation)
                        sequence += 1
                        snap["sequence"] = sequence
                        envelope = {"type": "snapshot", "body": snap}
                        if sessions := broker_sessions(terminal, snap.get("captured_at", 0)):
                            envelope["sessions"] = sessions
                        if recover_m1:
                            envelope["recover_m1"] = pending is None
                        stage = "publish"
                        ws.send(json.dumps(envelope))
                        if pending:
                            try:
                                response = minutes.result(terminal, pending)
                                if response:
                                    ws.send(json.dumps({"type":"m1_result", "body": response}))
                                    pending = None
                            except (ValueError, OSError):
                                logging.warning("Minute recovery response unavailable")
                            if pending and time.monotonic() >= pending["until"]:
                                pending = None
                        synced = time.monotonic()
                    try:
                        stage = "receive"
                        frame = json.loads(ws.recv(timeout=0.2))
                    except TimeoutError:
                        continue
                    stage = "handle"
                    if frame["type"] == "command":
                        if frame["generation"] != generation or frame["identity"] != config["identity"]:
                            raise ValueError("Executor identity mismatch")
                        fresh = journal.receive(frame)
                        if fresh:
                            # This one handoff follows the FULL SQLite commit above.
                            try:
                                terminal.execute(frame)
                            except PreconditionChanged as error:
                                result = {"command_id": frame["command_id"], "state": "rejected",
                                          "evidence": {"intent_hash": frame["intent_hash"],
                                                       "reason": str(error), "not_submitted": True,
                                                       "stage": "file_precondition_v1", "generation": generation,
                                                       "journal_recovered": True}}
                                journal.save_result(frame["command_id"], result)
                                ws.send(json.dumps({"type": "receipt", "body": result}))
                                continue
                        # Existing uncertain handoffs are queried, never rewritten.
                        # A file preflight rejection exists only in SQLite. A duplicate frame
                        # must not turn that durable refusal back into an executing command.
                        key = frame["command_id"]
                        result = terminal.query(key) or journal.result(key) or {
                            "command_id": key, "state": "executing", "evidence": {}}
                        journal.save_result(frame["command_id"], result)
                        ws.send(json.dumps({"type": "receipt", "body": result}))
                    elif frame["type"] == "m1_request" and recover_m1:
                        try:
                            minutes.request(terminal, frame, generation)
                            pending = {**frame, "until": time.monotonic() + 25}
                        except (ValueError, OSError, KeyError, TypeError):
                            logging.warning("Minute recovery request unavailable")
                    elif frame["type"] == "query_results":
                        for key in frame["command_ids"]:
                            result = terminal.query(key) or journal.result(key)
                            if result and result["state"] == "unknown":
                                result = recover(config, key) or result
                            if result and result["state"] in {"succeeded", "rejected", "unknown"}:
                                journal.save_result(key, result)
                                ws.send(json.dumps({"type": "receipt", "body": result}))
                    # Poll committed pending receipts, independent of the phone/app.
                    for key, in journal.db.execute("SELECT id FROM commands WHERE result IS NOT NULL"):
                        old = journal.result(key)
                        if old["state"] == "executing":
                            result = terminal.query(key)
                            if result:
                                journal.save_result(key, result)
                                ws.send(json.dumps({"type": "receipt", "body": result}))
        except (OSError, ConnectionClosed, InvalidStatus, InvalidMessage, TimeoutError) as error:
            logging.warning(
                "bridge_reconnect utc=%d stage=%s error=%s winerror=%s ws=%s http=%s",
                time.time(), stage, type(error).__name__, getattr(error, "winerror", None),
                getattr(getattr(error, "rcvd", None), "code", None),
                getattr(getattr(error, "response", None), "status_code", None),
            )
            time.sleep(5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    run(json.loads(Path(args.config).read_text(encoding="utf-8-sig")))


if __name__ == "__main__":
    main()
