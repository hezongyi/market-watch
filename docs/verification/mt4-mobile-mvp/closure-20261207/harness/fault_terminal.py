"""Task-local SSH RPC. Does not alter bridge configuration or its durable journal."""

import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, r"C:\App\MarketWatch-MT4-Demo\Bridge\market-watch-mt4-demo-58d67a63")
from adapters.mt4.agent.files import FileTerminal
from adapters.mt4.agent.journal import Journal

root = Path(r"C:\App\MarketWatch-MT4-Demo")
cfg = json.loads((root / "Private" / "bridge.json").read_text(encoding="utf-8-sig"))
assert cfg["identity"]["environment"] == "demo" and cfg["identity"]["currency"] == "CHF"
assert cfg["identity"]["terminal_id"] == "win-think-mw-demo-20261206"
terminal = FileTerminal(cfg["terminal_files"], cfg["identity"])
journal = Journal(cfg["journal_path"])
generation = None
stop = threading.Event()
handoffs = 0


def renew():
    while not stop.wait(1):
        if generation is not None:
            terminal.lease(generation)


thread = threading.Thread(target=renew, daemon=True)
thread.start()
try:
    for line in sys.stdin:
        q = json.loads(line)
        op = q["op"]
        try:
            if op == "lease":
                value = q["generation"]
                assert isinstance(value, int) and value > 0
                generation = value
                terminal.lease(value)
                out = {"generation": value}
            elif op == "snapshot":
                out = terminal.snapshot()
            elif op == "handoff":
                f = q["frame"]
                assert f["generation"] == generation and f["identity"] == cfg["identity"]
                fresh = journal.receive(f)
                if fresh:
                    terminal.execute(f)
                    handoffs += 1
                out = {"fresh": fresh, "handoffs_this_process": handoffs}
            elif op == "query":
                out = terminal.query(q["command_id"]) or journal.result(q["command_id"])
                if out:
                    journal.save_result(q["command_id"], out)
            elif op == "close":
                print(
                    json.dumps({"ok": True, "result": {"handoffs_this_process": handoffs}}),
                    flush=True,
                )
                break
            else:
                raise ValueError("Unsupported RPC")
            print(json.dumps({"ok": True, "result": out}), flush=True)
        except Exception as e:
            print(json.dumps({"ok": False, "error": type(e).__name__}), flush=True)
finally:
    stop.set()
    thread.join()
    journal.close()
    terminal.lock.close()
