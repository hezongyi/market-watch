"""Read-only, fixed Dec 2026 Dukascopy comparison. Does not install calendar profiles."""

import json
from collections import Counter
from datetime import UTC, datetime
from types import SimpleNamespace

from alerts.composite_chart import chart_page
from alerts.mt4_continuation import sources
from alerts.storage import (
    CompositeRevision,
    HistoryVersion,
    MarketDataset,
    RealtimeMapping,
    now_ms,
    transaction,
)
from alerts.trading.candle_quality import BOUNDED, assess, read_quality, source_context
from alerts.trading.models import Account
from sqlalchemy import event, select

# Broker calendar reports xx:xx:59 boundaries. Count fully closed minutes only.
URL = "https://www.dukascopy.com/swiss/english/marketwatch/trading-breaks-calendar/"
MT4 = "https://www.dukascopy.com/swiss/english/forex/mt4-accounts/"
REGULAR = "https://www.dukascopy.com/swiss/english/forex/forex-trading-accounts/link/"
SYMBOLS = ("EURUSD", "USDCAD", "XAUUSD")


def december_profile(identity, symbol):
    gold = symbol == "XAUUSD"
    if symbol not in SYMBOLS or identity.get("basis") != "bid":
        raise ValueError("outside sample")
    binding = {
        k: identity[k]
        for k in ("source", "channel", "environment", "provider_symbol", "account_scope")
    }
    mt4 = (
        identity["source"],
        identity["channel"],
        identity["environment"],
        identity["provider_symbol"],
    ) == ("mt4", "dukascopy", "demo", symbol)
    history = (
        identity["source"],
        identity["channel"],
        identity["environment"],
        identity["provider_symbol"],
        identity["account_scope"],
    ) == ("dukascopy", "python", "historical", symbol[:3] + "/" + symbol[3:], "public")
    if not (mt4 or history):
        raise ValueError("sample source mismatch")
    weekly = [dict(start=4 * 1440 + 1020, end=6 * 1440 + 1020)]
    if gold:
        weekly.extend(dict(start=d * 1440 + 1020, end=d * 1440 + 1080) for d in (0, 1, 2, 3, 6))
    return dict(
        revision="dec-2026-shadow-only",
        source_session=dict(
            **binding,
            timezone="America/New_York",
            reviewed_start="2026-12-20T00:00:00Z",
            reviewed_end="2026-12-28T00:00:00Z",
            weekly_closures=sorted(weekly, key=lambda c: c["start"]),
            evidence_url=MT4 if mt4 else REGULAR,
            applicability="Christmas comparison only. No trading admission. " + REGULAR,
        ),
        closures=[
            dict(
                start="2026-12-24T18:45:00Z" if gold else "2026-12-25T08:00:00Z",
                end="2026-12-27T22:59:00Z" if gold else "2026-12-25T21:59:00Z",
                reason="Christmas Day",
                source=URL,
            )
        ],
    )


def compare(db, symbol, selected, at):
    rev = db.get(CompositeRevision, selected["revision_id"])
    history = db.get(HistoryVersion, rev.history_version_id)
    mapping = db.get(RealtimeMapping, rev.mapping_id)
    profiles = tuple(
        december_profile(db.get(MarketDataset, key).identity, symbol)
        for key in (history.dataset_id, mapping.target_dataset_id)
    )
    for frame in ("H1", "H4", "D1"):
        binding = SimpleNamespace(
            composite_id=rev.composite_id,
            revision_id=rev.id,
            calendar="ny17",
            timeframe=frame,
            history_version_id=history.id,
            mapping_id=mapping.id,
        )
        ctx = source_context(db, binding, at)
        page = chart_page(
            db,
            rev.composite_id,
            frame,
            revision_id=rev.id,
            input_revision=ctx[2],
            count=160,
            now=at,
        )
        rows = [r for r in page["bars"] if r["start"] >= 1797724800000 and r["end"] <= at]
        original = read_quality(db, binding, rows, at, context=ctx)
        shadow = read_quality(db, binding, rows, at, context=(*ctx[:3], profiles, *ctx[4:]))
        changes = []
        for start, f in shadow.items():
            if f.grade == "B" or f.gaps:
                changes.append(
                    dict(
                        start=start,
                        grade=f.grade,
                        reason=f.reason,
                        gaps=f.gaps,
                        close=assess(f, "close", BOUNDED).allowed,
                        atr=assess(f, "atr", BOUNDED).allowed,
                    )
                )
        yield dict(
            symbol=symbol,
            timeframe=frame,
            revision=rev.id,
            input_revision=ctx[2],
            at=at,
            baseline=Counter(f.reason for f in original.values()),
            shadow=Counter(f.reason for f in shadow.values()),
            changes=changes,
        )


def main():
    with transaction() as db:
        # Chart reads take FOR SHARE on immutable versions. Allow SELECT only and roll back.
        @event.listens_for(db.connection(), "before_cursor_execute")
        def guard(conn, cursor, statement, *args):
            if not statement.lstrip().upper().startswith("SELECT "):
                raise RuntimeError("unexpected write during shadow")

        accounts = list(
            db.scalars(
                select(Account).where(
                    Account.identity["environment"].as_string() == "demo", Account.enabled.is_(True)
                )
            )
        )
        if len(accounts) != 1:
            raise ValueError("requires one enabled demo")
        selected = sources(db, accounts[0])
        at = min(now_ms(), int(datetime(2026, 12, 28, tzinfo=UTC).timestamp() * 1000))
        report = [row for symbol in SYMBOLS for row in compare(db, symbol, selected[symbol], at)]
        db.rollback()
    print(json.dumps(report))


if __name__ == "__main__":
    main()
