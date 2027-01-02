"""Disposable OMS runtime. Checkpoints are internal, never accepted from a client."""

import base64
import json
import zlib
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .. import storage as st
from ..config import settings
from ..domain import Calendar, scheduled_open
from ..trading import models as m
from ..trading.market_inputs import HistoryPolicy
from .example import ACCOUNT, HOUR, START, heartbeat, seed, step, sync
from .market import Tape, synthetic_snapshot
from .terminal import VirtualTerminal


def encode(data):
    return base64.b64encode(zlib.compress(data, 1)).decode("ascii")


def decode(value):
    stream = zlib.decompressobj()
    data = stream.decompress(base64.b64decode(value, validate=True), 64 * 1024**2)
    if not stream.eof or stream.unused_data:
        raise ValueError("Invalid checkpoint")
    return data


class Runtime:
    def __init__(self, checkpoint, page=None):
        self.practice = (checkpoint or {}).get("practice") or (
            {k: page.get(k) for k in ("symbol", "balance", "model", "allow_gaps")} if page else None
        )
        self.tape = Tape(0 if self.practice else START - 7 * 24 * HOUR)
        if checkpoint:
            if checkpoint["schema"] != 1:
                raise ValueError("Incompatible checkpoint")
            for name in ("broker", "oms"):
                Path(name).write_bytes(decode(checkpoint[name]))
            self.tape.advance(checkpoint["at"])
            self.tape.quotes = checkpoint["quotes"]
            for key, minutes in json.loads(decode(checkpoint["minutes"])).items():
                self.tape.minutes[key] = {
                    int(at): {
                        k: (Decimal(v) if k in ("open", "high", "low", "close") else v)
                        for k, v in bar.items()
                    }
                    for at, bar in minutes.items()
                }
        elif not self.practice:
            for at in range(self.tape.at, START + 1, 60000):
                self.tape.advance(at)
                if scheduled_open(st.instant(at), Calendar.NY17):
                    # Deterministic triangular waves with three different minute periods.
                    n = (START - at) // 60000
                    ticks = (
                        sum(abs(n % (2 * span) - span) - span // 2 for span in (331, 83, 19))
                        if n
                        else 0
                    )
                    bid = Decimal("1.10000") + Decimal("0.00001") * ticks
                    self.tape.quote("EURUSD", str(bid), str(bid + Decimal("0.00010")))
        from .minute_model import MODEL, mark

        self.modeled = bool(
            self.practice
            and self.practice.get("model") == MODEL
            and self.practice["symbol"] == "EURUSD"
        )
        self.tape.allow_gaps = bool(self.modeled and self.practice.get("allow_gaps"))
        policy = HistoryPolicy.ACCOUNT
        if self.modeled:
            policy = HistoryPolicy.ESTIMATE if self.tape.allow_gaps else HistoryPolicy.STRICT
        if self.tape.allow_gaps and not checkpoint:
            from .minute_model import record_gap

            for prior, current in zip(page["bars"], page["bars"][1:]):
                for t in range(prior["end"], current["start"], 60000):
                    if scheduled_open(st.instant(t), Calendar.NY17):
                        record_gap(self.practice, t, "prefix")
        if page and not (self.modeled and checkpoint):
            from .playback import load_prefix

            load_prefix(self.tape, page)
            if self.modeled:
                mark(self.tape, Decimal(page["bars"][-1]["close"]))
        snap = synthetic_snapshot(self.tape, practice=bool(self.practice))
        if self.practice:
            snap["instruments"][0].update(
                symbol=self.practice["symbol"], trade_allowed=self.modeled
            )
            snap.update(
                trading_allowed=self.modeled,
                balance=str(self.practice["balance"]),
                equity=str(self.practice["balance"]),
                free_margin=str(self.practice["balance"]),
            )
        self.terminal = VirtualTerminal(self.tape, snap, "broker")
        self.engine = create_engine("sqlite:///oms")
        self.factory = sessionmaker(
            self.engine, expire_on_commit=False, info=self.tape.session_info(policy)
        )
        if not checkpoint:
            st.bootstrap(self.engine)
            with self.factory.begin() as db:
                seed(
                    db,
                    snap,
                    min(self.tape.minutes.get(self.practice["symbol"], {}), default=self.tape.at)
                    if self.practice
                    else self.tape.at - 7 * 24 * HOUR,
                    at=self.tape.at,
                    symbol=(self.practice or {}).get("symbol", "EURUSD"),
                )
                db.add(m.Grant(agent_id="mobile-session", account_id=ACCOUNT, write=True))

    def checkpoint(self):
        return dict(
            schema=1,
            practice=self.practice,
            at=self.tape.at,
            quotes=self.tape.quotes,
            minutes=encode(json.dumps(self.tape.minutes, default=str).encode()),
            oms=encode(Path("oms").read_bytes()),
            broker=encode(Path("broker").read_bytes()),
        )

    def pump(self):
        with self.factory.begin() as db:
            heartbeat(db)
            sync(db, self.terminal)
        actions = []
        for _ in range(24):
            payload = step(self.factory, self.terminal)
            if not payload:
                break
            actions.append(payload)
        else:
            raise ValueError("Command budget exceeded")
        return actions


@contextmanager
def resume(checkpoint, page=None):
    if settings.database_url != "sqlite://" or any(
        Path(name).exists() for name in ("broker", "oms")
    ):
        raise RuntimeError("New sandbox required")
    settings.oms_watch_accounts = frozenset({ACCOUNT})
    settings.oms_touch_accounts = frozenset({ACCOUNT})
    settings.oms_trend_pending_accounts = frozenset({ACCOUNT})
    token = st._simulation_clock.set(Tape(START))
    try:
        runtime = Runtime(checkpoint, page)
        st._simulation_clock.set(runtime.tape)
        local = st._local_session.set(runtime.factory)
        try:
            yield runtime
        finally:
            st._local_session.reset(local)
            runtime.engine.dispose()
            runtime.terminal.close()
    finally:
        st._simulation_clock.reset(token)
