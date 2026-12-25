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
