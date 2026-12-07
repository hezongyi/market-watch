"""Local private Unix socket -> exact win-think SSH subprocess."""

import json
import os
import socket
import subprocess
from pathlib import Path

root = Path("/tmp/mw-mt4-closure-20261207-private")
path = root / "terminal.sock"
assert not path.exists()


def start():
    return subprocess.Popen(
        [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "win-think",
            r"C:\App\MarketWatch-MT4-Demo\Bridge\venv\Scripts\python.exe",
            "-u",
            r"C:\App\MarketWatch-MT4-Demo\Private\closure-fault-terminal.py",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=open(root / "terminal-stderr.txt", "ab"),
        text=True,
        bufsize=1,
    )


p = start()
server = socket.socket(socket.AF_UNIX)
server.bind(str(path))
os.chmod(path, 0o600)
server.listen(1)
print("Private terminal relay listening", flush=True)
try:
    conn, _ = server.accept()
    with conn, conn.makefile("r") as reader:
        for line in reader:
            q = json.loads(line)
            if q["op"] == "restart":
                p.stdin.write(json.dumps({"op": "close"}) + "\n")
                p.stdin.flush()
                old = json.loads(p.stdout.readline())
                p.wait(timeout=15)
                assert p.returncode == 0 and old["ok"]
                p = start()
                out = {"ok": True, "result": {"process_reopened": True, "previous": old["result"]}}
            else:
                p.stdin.write(line)
                p.stdin.flush()
                reply = p.stdout.readline()
                assert reply, "Remote RPC closed; preserve broker state"
                out = json.loads(reply)
            conn.sendall((json.dumps(out) + "\n").encode())
finally:
    if p.poll() is None:
        p.stdin.close()
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            p.terminate()
    server.close()
    path.unlink(missing_ok=True)
