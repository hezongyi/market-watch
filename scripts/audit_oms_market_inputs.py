"""Read-only, account-scoped evidence inventory. Never grants trading permission."""

import argparse
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from alerts.composite_chart import chart_page
from alerts.storage import (
    CompositeInputEvent,
    CompositeMinuteInput,
    HistoryVersion,
    MarketDataset,
    now_ms,
    transaction,
)
from alerts.trading.candle_quality import (
    BOUNDED,
    LIMITS,
    STRICT,
    assess,
    read_quality,
    source_context,
    verify_session_identity,
)
from alerts.trading.domain import digest
from alerts.trading.market_binding import selected
from alerts.trading.models import Account
from sqlalchemy import event, func, select, text


def cutoff(s):
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if t.tzinfo is None or t.timestamp() < 0:
        raise ValueError("explicit timestamp with timezone required")
    return int(t.timestamp() * 1000)


def binding_at(db, acct, symbol, at):
    if (
        not acct.enabled
        or acct.identity["environment"] != "demo"
        or "dukascopy" not in acct.identity["broker"].lower()
    ):
        raise ValueError("enabled Dukascopy demo required")
    pair = selected(db, acct, symbol, ready=False)
    if not pair:
        raise ValueError("missing or ambiguous active demo binding")
    rev, target = pair
    if (rev.activated_at or rev.created_at) > at or rev.rules["aggregation_calendar"] != "ny17":
        raise ValueError("active binding unavailable at cutoff")
    history = db.get(HistoryVersion, rev.history_version_id)
    original = db.get(MarketDataset, history.dataset_id).identity
    if (
        original["source"],
        original["channel"],
        original["basis"],
        original["provider_symbol"],
        original["environment"],
        original["account_scope"],
    ) != ("dukascopy", "python", "bid", symbol[:3] + "/" + symbol[3:], "historical", "public"):
        raise ValueError("history mismatch")
    return rev, history, (original, target.identity)


def missing_period(binding, bars, at, ctx):
    from alerts.calendar_profile import closures_from
    from alerts.composite_series import period
    from alerts.domain import calendar_from, scheduled_open
    from alerts.storage import instant

    calendars = [
        (calendar_from(binding.calendar, p, explicit=True), closures_from(p)) for p in ctx[3]
    ]
    cutoff = period(at, binding.timeframe, binding.calendar)[0]
    for index, bar in enumerate(bars):
        end = bars[index + 1].start if index + 1 < len(bars) else cutoff
        for minute in range(bar.end, end, 60000):
            cal, closures = calendars[int(minute >= ctx[1])]
            stamp = instant(minute)
            if (
                not cal.session
                or not cal.session.reviewed_start <= stamp < cal.session.reviewed_end
                or scheduled_open(stamp, cal, closures=closures)
            ):
                return bar.end
    return None


def summarize(facts, binding, at, ctx):
    bars = list(facts.values())
    missing = missing_period(binding, bars[-15:], at, ctx)
    return dict(
        count=len(bars),
        reasons=Counter(f.reason for f in bars),
        strict_close=sum(assess(f, "close", STRICT).allowed for f in bars),
        bounded_close=sum(assess(f, "close", BOUNDED).allowed for f in bars),
        first_unverified_period=missing_period(binding, bars, at, ctx),
        missing_or_unverified_after=missing,
        last_15_all_a=missing is None
        and len(bars) >= 15
        and all(assess(f, "atr", STRICT).allowed for f in bars[-15:]),
        bars=[
            dict(
                start=f.start,
                grade=f.grade,
                reason=f.reason,
                expected=f.expected or None,
                observed=f.observed or None,
                gaps=f.gaps or None,
            )
            for f in bars
        ],
    )


def audit(db, acct, symbol, frames, at, count, candidate=None, *, include=False):
    from alerts.calendar_profile import Profile

    rev, h, identities = binding_at(db, acct, symbol, at)
    if candidate is not None:
        candidate = tuple(
            Profile.model_validate(candidate[key]).model_dump(mode="json")
            for key in ("history", "terminal")
        )
        for profile, identity in zip(candidate, identities, strict=True):
            if not profile.get("source_session"):
                raise ValueError("candidate session missing")
            verify_session_identity(profile, identity)
    ev = CompositeInputEvent
    n, first, last, low, high = db.execute(
        select(
            func.count(),
            func.min(ev.created_at),
            func.max(ev.created_at),
            func.min(ev.input_revision),
            func.max(ev.input_revision),
        ).where(ev.revision_id == rev.id, ev.created_at <= at)
    ).one()
    if not h.published_at or h.published_at > at:
        raise ValueError("history unpublished at cutoff")
    if n and (low != 1 or n != high):
        raise ValueError("non-contiguous input events")
    minute = CompositeMinuteInput
    latest = db.scalar(
        select(func.max(minute.start)).where(
            minute.revision_id == rev.id, minute.input_revision <= (high or 0)
        )
    )
    watermark = rev.seam if latest is None else latest + 60000
    if watermark > at:
        raise ValueError("future minute in archive")
    result = dict(
        kind="static_coverage_only",
        as_of=at,
        symbol=symbol,
        scope=digest(identities)[:16],
        revision=rev.id,
        history=h.id,
        published_at=h.published_at,
        seam=rev.seam,
        events=dict(
            count=n,
            first=first,
            last=last,
            low=low,
            high=high,
            contiguous=bool(n and low == 1 and n == high),
        ),
        frames={},
    )
    if __package__:
        from .oms_input_archive import inventory
    else:
        from oms_input_archive import inventory
    result["archive"] = inventory(db, rev, h, identities[1], at, include=include)
    for frame in frames:
        binding = SimpleNamespace(
            revision_id=rev.id,
            history_version_id=h.id,
            mapping_id=rev.mapping_id,
            composite_id=rev.composite_id,
            calendar="ny17",
            timeframe=frame,
        )
        current = source_context(db, binding, max(at, now_ms()))
        if (high or 0) > current[2]:
            raise ValueError("event beyond committed preparation")
        ctx = (*current[:2], high or 0, *current[3:5], min(watermark, current[5]))
        result.update(
            input_revision=ctx[2],
            confirmed_end=ctx[5],
            calendars=[
                {
                    k: (p.get("source_session") or {}).get(k)
                    for k in ("reviewed_start", "reviewed_end")
                }
                | {"revision": p.get("revision")}
                for p in ctx[3]
            ],
        )
        from alerts.live_window import lower_bound
        from alerts.trading.references import pinned

        outside = rev.seam < lower_bound(at)
        if outside and rev.id not in pinned(db):
            raise ValueError("outside available tail without a retained plan")
        page = chart_page(
            db,
            rev.composite_id,
            frame,
            count=count + 1,
            retained=outside,
            revision_id=rev.id,
            input_revision=ctx[2],
            now=at,
        )
        rows = [b for b in page["bars"] if b["end"] <= at][-count:]
        data = {
            "baseline": summarize(
                read_quality(db, binding, rows, at, context=ctx), binding, at, ctx
            )
        }
        if candidate:
            shadow = (*ctx[:3], candidate, *ctx[4:])
            data["candidate"] = summarize(
                read_quality(db, binding, rows, at, context=shadow, audit_calendar=True),
                binding,
                at,
                shadow,
            )
        result["frames"][frame] = data
    return result


def run(args):
    if (
        args.environment != "demo"
        or args.symbol not in {"EURUSD", "USDCAD", "XAUUSD"}
        or not 1 <= args.bars <= 512
    ):
        raise ValueError("invalid demo inventory range")
    frames = args.frames.split(",")
    if len(set(frames)) != len(frames) or not set(frames) <= LIMITS.keys():
        raise ValueError("unsupported frames")
    candidate = json.loads(args.candidate.read_text()) if args.candidate else None
    with transaction() as db:
        conn = db.connection()
        if conn.dialect.name == "postgresql":
            db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            db.execute(text("SET LOCAL statement_timeout='10s'"))

        @event.listens_for(conn, "before_cursor_execute")
        def guard(conn, cursor, statement, *args):
            if not statement.lstrip().upper().startswith("SELECT "):
                raise RuntimeError("inventory cannot write")

        q = select(Account).where(
            Account.enabled.is_(True), Account.identity["environment"].as_string() == "demo"
        )
        if args.account:
            q = q.where(Account.id == args.account)
        matches = list(db.scalars(q.limit(2)))
        if len(matches) != 1:
            raise ValueError("select exactly one enabled demo")
        now = now_ms()
        if args.as_of and args.as_of > now:
            raise ValueError("future cutoff")
        report = audit(
            db,
            matches[0],
            args.symbol,
            frames,
            now if args.as_of is None else args.as_of,
            args.bars,
            candidate,
            include=args.include_journal,
        )
        if args.timeline_rule:
            if __package__:
                from .oms_input_archive import timeline_export
            else:
                from oms_input_archive import timeline_export
            report = timeline_export(
                db, matches[0], report, json.loads(args.timeline_rule.read_text())
            )
        db.rollback()
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--environment", required=True, choices=["demo"])
    p.add_argument("--account")
    p.add_argument("--symbol", required=True)
    p.add_argument("--frames", default="H1,H4,D1")
    p.add_argument("--bars", type=int, default=30)
    p.add_argument("--as-of", type=cutoff)
    p.add_argument("--candidate", type=Path)
    p.add_argument("--timeline-rule", type=Path)
    p.add_argument("--include-journal", action="store_true")
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    output = json.dumps(run(args), indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(output)
    else:
        print(output, end="")
