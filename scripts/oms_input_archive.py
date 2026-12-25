"""Read-only ordered input journal. Recorded timestamps approximate visibility, not commit time."""

from alerts.source_registry import collection_identity
from alerts.storage import CompositeInputEvent, CompositeMinuteInput, SourceMinuteRevision
from alerts.trading.domain import digest
from sqlalchemy import select


def journal(db, rev, identity, at):
    event, minute, raw = CompositeInputEvent, CompositeMinuteInput, SourceMinuteRevision
    source = collection_identity(identity).key
    query = (
        select(event, minute, raw)
        .outerjoin(
            minute,
            (minute.revision_id == event.revision_id)
            & (minute.input_revision == event.input_revision),
        )
        .outerjoin(raw, minute.source_revision_id == raw.id)
        .where(event.revision_id == rev.id, event.created_at <= at)
        .order_by(event.input_revision, minute.start)
    )
    last = stamp = 0
    heads = {}
    record = None
    expected = {}
    for ev, m, r in db.execute(query.execution_options(yield_per=500)):
        if ev.input_revision != last:
            if expected or ev.input_revision != last + 1 or ev.created_at < stamp:
                raise ValueError("incomplete or unordered input events")
            if record:
                yield record
            manifest = ev.input_manifest
            if manifest["source_id"] != source or manifest["schema"] != 1:
                raise ValueError("unexpected input identity")
            expected = {item["start"]: item for item in manifest["minutes"]}
            if not expected or len(expected) != len(manifest["minutes"]):
                raise ValueError("empty or duplicate input")
            last, stamp = ev.input_revision, ev.created_at
            record = dict(input_revision=last, recorded_at=stamp, minutes=[])
        if not m or not r or m.event_id != ev.id or m.start != r.start or r.source_id != source:
            raise ValueError("missing or mixed source revision")
        change = expected.pop(m.start, None)
        if (
            not change
            or change["source_revision_id"] != r.id
            or change["previous_source_revision_id"] != heads.get(m.start)
            or r.data["timestamp"] != m.start
            or not r.data["complete"]
            or m.start < rev.seam
            or m.start % 60000
            or m.start + 60000 > stamp
            or max(r.received_at, r.observed_at) > at
        ):
            raise ValueError("invalid source revision chain or visibility")
        heads[m.start] = r.id
        record["minutes"].append(
            dict(
                start=m.start,
                source_revision=r.id,
                received_at=r.received_at,
                observed_at=r.observed_at,
                ohlc=[r.data[k] for k in ("open", "high", "low", "close")],
            )
        )
    if expected:
        raise ValueError("incomplete final event")
    if record:
        yield record


def inventory(db, rev, history, identity, at, *, include=False):
    import json
    from collections import Counter

    from alerts.trading.references import requirements

    retained = Counter(r.timeframe for r in requirements(db) if r.binding["revision_id"] == rev.id)
    report = dict(
        visibility="approximate_recorded_time",
        checksum=history.manifest["checksum"],
        references=dict(retained),
        minutes=0,
        payload_bytes=0,
        older_than_90d=0,
        reclaimable=0,
        chain=digest([history.id, rev.id, rev.seam, history.manifest["checksum"]]),
    )
    for item in journal(db, rev, identity, at):
        report["minutes"] += len(item["minutes"])
        report["payload_bytes"] += len(json.dumps(item, separators=(",", ":")).encode())
        report["chain"] = digest([report["chain"], item])
        if item["recorded_at"] < at - 90 * 86400000:
            report["older_than_90d"] += 1
        if include:
            report.setdefault("journal", []).append(item)
    return report


def timeline_export(db, acct, report, rule):
    """Project recorded Demo evaluations, never interpolate unobserved decisions."""
    from alerts.composite_chart import chart_page
    from alerts.composite_series import period
    from alerts.live_window import lower_bound
    from alerts.trading.candle_quality import source_context
    from alerts.trading.managed_exit import scheduled_bars
    from alerts.trading.models import Event, Revision
    from alerts.trading.schemas import PriceSignal

    version = db.get(Revision, (rule["plan_id"], rule["version"]))
    if not version or version.account_id != acct.id or version.approved_at is None:
        raise ValueError("approved account revision required")
    step = next((s for s in version.spec["steps"] if s["id"] == rule["step_id"]), None)
    if not step or step["intent"]["symbol"] != rule["symbol"]:
        raise ValueError("missing approved signal")
    signal = PriceSignal.model_validate(step["condition"]["signal"])
    if PriceSignal.model_validate(rule["signal"]) != signal:
        raise ValueError("rule differs from approved signal")
    at = report["as_of"]
    if (
        signal.basis != "trend"
        or signal.revision_id != report["revision"]
        or signal.history_version_id != report["history"]
        or rule["symbol"] != report["symbol"]
        or not report["published_at"] <= rule["started"] < rule["deadline"] <= at
    ):
        raise ValueError("only matching, elapsed trend windows with published history")
    scope, seam, _, profiles, start, _ = source_context(db, signal, at)
    if scope != "workspace:default":
        raise ValueError("unexpected scope")
    frame = signal.timeframe
    origin = period(start, frame, signal.calendar)[0]
    calendar_hash = digest([signal.calendar, seam, profiles])
    schedule = []
    closed = []
    cursor = origin
    while cursor < rule["deadline"]:
        left, right = period(cursor, frame, signal.calendar)
        if right <= cursor or len(schedule) + len(closed) >= 100000:
            raise ValueError("invalid or oversized period range")
        schedule.append((left, right))
        cursor = right
    trading = set(scheduled_bars(db, signal, origin, cursor))
    closed = [pair for pair in schedule if pair not in trading]
    if not trading or min(trading)[0] != origin:
        raise ValueError("missing ATR origin")
    points = [p.model_dump(mode="json") for p in signal.points]
    proof = select(Event).where(
        Event.account_id == acct.id,
        Event.plan_id == rule["plan_id"],
        Event.kind == "market_close_checked",
        Event.observed_at <= at,
    )
    observations = []
    for ev in db.scalars(proof):
        payload = ev.payload
        if (payload["version"], payload["step_id"]) != (rule["version"], rule["step_id"]):
            continue
        if (
            payload["points"] != points
            or payload["symbol"] != rule["symbol"]
            or any(
                payload[k] != getattr(signal, k)
                for k in (
                    "timeframe",
                    "revision_id",
                    "history_version_id",
                    "mapping_id",
                    "calendar",
                )
            )
        ):
            raise ValueError("decision binding mismatch")
        facts = payload["evidence"]
        value = facts.get("checked_revision", facts.get("input_revision"))
        if (
            type(value) is not int
            or not 0 <= value <= report["input_revision"]
            or facts.get("direction", signal.direction) != signal.direction
            or payload["checked_at"] > at
        ):
            raise ValueError("missing decision evidence")
        observations.append((payload["checked_at"], value, payload["close_at"]))
    if not observations or len(observations) > 512:
        raise ValueError("no bounded decision history; use static coverage only")
    contract = {
        k: rule["contract"][k]
        for k in ("symbol", "version", "tick_size", "tick_value", "lot_min", "lot_step")
    }
    safe = {k: rule[k] for k in ("started", "deadline", "symbol", "lot_cap", "stop", "budget_usd")}
    safe.update(signal=signal.model_dump(mode="json", exclude={"quality"}), contract=contract)
    result = dict(
        rule=safe,
        calendar_hash=calendar_hash,
        atr_origin=origin,
        scheduled_periods=sorted(trading),
        closed_periods=closed,
        versions=[],
        visibility="recorded_decision_inputs",
        chain=report["archive"]["chain"],
    )
    for stamp, value in sorted({(t, v) for t, v, _ in observations}):
        if value:
            created = db.scalar(
                select(CompositeInputEvent.created_at).where(
                    CompositeInputEvent.revision_id == signal.revision_id,
                    CompositeInputEvent.input_revision == value,
                )
            )
            if created is None or created > stamp:
                raise ValueError("input not visible at decision")
        before = min(stamp, rule["deadline"])
        bars = []
        while before > origin:
            page = chart_page(
                db,
                signal.composite_id,
                frame,
                before=before,
                count=512,
                now=stamp,
                revision_id=signal.revision_id,
                input_revision=value,
                retained=seam < lower_bound(stamp),
            )
            if page["pending"]:
                raise ValueError("unavailable period artifacts")
            sparse = [r for r in page["bars"] if r["end"] <= stamp and not r.get("complete")]
            minutes = {}
            if sparse:
                from alerts.trading.candle_quality import read_quality
                from sqlalchemy import func

                latest = db.scalar(
                    select(func.max(CompositeMinuteInput.start)).where(
                        CompositeMinuteInput.revision_id == signal.revision_id,
                        CompositeMinuteInput.input_revision <= value,
                    )
                )
                watermark = seam if latest is None else latest + 60000
                read_quality(
                    db,
                    signal,
                    sparse,
                    stamp,
                    context=(scope, seam, value, profiles, start, watermark),
                    minute_evidence=minutes,
                )
            for row in page["bars"]:
                if row["end"] > stamp:
                    continue
                if (row["start"], row["end"]) not in trading:
                    raise ValueError("unexpected observation in closed period")
                bars.append(
                    {
                        k: v
                        for k, v in row.items()
                        if k
                        in (
                            "start",
                            "end",
                            "open",
                            "high",
                            "low",
                            "close",
                            "complete",
                            "source_confirmed",
                            "time_closed",
                            "coverage_complete",
                            "gap_before",
                            "session_conflict",
                            "observed_minutes",
                            "composite_revision_id",
                            "input_revision",
                        )
                    }
                )
                if row["start"] in minutes:
                    bars[-1]["minutes"] = minutes[row["start"]]
            if not page["has_more"]:
                break
            if not page["next_before"] or page["next_before"] >= before:
                raise ValueError("history page did not advance")
            before = page["next_before"]
        result["versions"].append(
            dict(
                visible_at=stamp,
                input_revision=value,
                calendar_hash=calendar_hash,
                symbol=rule["symbol"],
                bars=sorted(bars, key=lambda x: x["start"]),
                **{
                    k: getattr(signal, k)
                    for k in (
                        "composite_id",
                        "revision_id",
                        "history_version_id",
                        "mapping_id",
                        "timeframe",
                        "calendar",
                    )
                },
            )
        )
    return result
