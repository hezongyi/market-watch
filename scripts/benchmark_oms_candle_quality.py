import time
from types import SimpleNamespace as NS

from alerts.capabilities.context import CapabilityError
from alerts.composite_chart import chart_page
from alerts.mt4_continuation import sources
from alerts.storage import CompositeRevision, now_ms, transaction
from alerts.trading.candle_quality import STRICT
from alerts.trading.entry_quality import evaluate
from alerts.trading.models import Account
from alerts.trading.quality_watch import observe_entry
from alerts.trading.schemas import PriceSignal
from sqlalchemy import event, select

for count in (1, 10, 50):
    with transaction() as db:
        calls = []

        @event.listens_for(db.connection(), "before_cursor_execute")
        def guard(conn, cursor, statement, *args):
            if not statement.lstrip().upper().startswith("SELECT "):
                raise RuntimeError("read only")
            calls.append(1)

        acct = db.scalars(
            select(Account).where(
                Account.enabled.is_(True), Account.identity["environment"].as_string() == "demo"
            )
        ).one()
        base = sources(db, acct)["EURUSD"]
        rev = db.get(CompositeRevision, base["revision_id"])
        now = now_ms()
        rows = chart_page(db, base["composite_id"], "H4", revision_id=rev.id, count=30, now=now)[
            "bars"
        ]
        bars = [b for b in rows if b["end"] <= now]
        chosen = next(
            i
            for i in reversed(range(2, len(bars)))
            if all(r["complete"] for r in bars[i - 2 : i + 1])
        )
        end = bars[chosen]["end"]
        signal = PriceSignal(
            **base,
            history_version_id=rev.history_version_id,
            mapping_id=rev.mapping_id,
            basis="trend",
            direction="below",
            timeframe="H4",
            points=[
                dict(start=x["start"], field="price", price=x["close"])
                for x in bars[chosen - 2 : chosen]
            ],
        )
        step = NS(condition=NS(signal=signal))
        calls.clear()
        t = time.monotonic()
        for i in range(count):
            try:
                evaluate(
                    db, signal, "EURUSD", now, STRICT, latest=False, cutoff=end, account_id=acct.id
                )
            except CapabilityError as e:
                raise RuntimeError(e.code) from None
            if time.monotonic() - t > 4:
                break
        print(
            "cold",
            count,
            i + 1,
            end,
            len(calls),
            round((time.monotonic() - t) * 1000, 3),
            flush=True,
        )
        calls.clear()
        t = time.monotonic()
        for i in range(count):
            observe_entry(
                db, acct, NS(id=str(i)), None, step, now - 1000, now, dict(next_check=now + 10000)
            )
        print("idle", count, len(calls), round((time.monotonic() - t) * 1000, 3), flush=True)
        db.rollback()
