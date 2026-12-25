"""Bounded demo recovery over a separate, read-only EA mailbox."""

import json
import time
from uuid import UUID

from .files import atomic


def request(terminal, frame, generation):
    if terminal.identity["environment"] != "demo" or frame["generation"] != generation:
        raise ValueError("minute generation mismatch")
    symbol = frame["symbol"]
    start, end = frame["start"], frame["end"]
    ident = frame["request_id"]
    if (
        str(UUID(ident)) != ident
        or symbol not in ("USDCAD", "EURUSD", "XAUUSD")
        or start % 60000
        or end % 60000
        or not 0 < end - start <= 14400000
    ):
        raise ValueError("invalid minute request")
    fields = [ident, generation, symbol, start // 1000, end // 1000, int(time.time()) + 20]
    atomic(terminal.root / "minutes.tsv", "\t".join(map(str, fields)) + "\n")


def result(terminal, expected):
    path = terminal.root / "minutes.json"
    if not path.exists():
        return
    response = json.loads(path.read_text(encoding="utf-8-sig"))
    if any(response.get(k) != expected[k] for k in ("request_id", "generation", "symbol")):
        return
    if response.pop("identity", None) != terminal.identity:
        raise ValueError("minute response identity mismatch")
    return response
