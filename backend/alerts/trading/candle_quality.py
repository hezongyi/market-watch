"""Purpose-specific evidence for approved entries, independent of chart display."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .domain import digest

MINUTE = 60_000
LIMITS = {"H1": (1, 1), "H4": (3, 2), "D1": (10, 3)}
STRICT = "anchor_scope_v1"
BOUNDED = "confirmed_gaps_v1"
PURPOSES = frozenset({"index", "price", "open", "close", "high", "low", "atr"})


def policy_digest(policy, timeframe):
    return digest([policy, timeframe, LIMITS.get(timeframe), 3, sorted(PURPOSES)])


@dataclass(frozen=True)
class Facts:
    start: int
    end: int
    timeframe: str
    grade: str
    reason: str
    expected: int = 0
    observed: int = 0
    gaps: tuple = ()
    head: bool = False
    tail: bool = False

    @property
    def longest(self):
        return max(((b - a) // MINUTE for a, b in self.gaps), default=0)


@dataclass(frozen=True)
class Decision:
    grade: str
    allowed: bool
    reason: str
    purpose: str


def assess(facts, purpose, policy):
    reason = facts.reason
    if policy not in (STRICT, BOUNDED) or purpose not in PURPOSES or facts.timeframe not in LIMITS:
        reason = "UNKNOWN_POLICY"
    elif facts.grade == "A":
        reason = "OK"
    elif facts.grade == "B" and policy == BOUNDED:
        if purpose in {"high", "low", "atr"}:
            reason = "EXTREME_UNVERIFIED"
        elif purpose == "open" and not facts.head:
            reason = "OPEN_MISSING"
        elif purpose == "close" and not facts.tail:
            reason = "TAIL_MISSING"
        else:
            reason = "BOUNDED_GAP"
    elif facts.grade == "B":
        reason = "COVERAGE_REQUIRED"
    return Decision(
        facts.grade, reason in {"OK", "BOUNDED_GAP"} and facts.grade in ("A", "B"), reason, purpose
    )


def inspect_bar(bar, timeframe, as_of, *, expected=None, observed=None):
    """expected and observed are sorted UTC M1 starts. Never infer positions from a count."""
    start, end = bar["start"], bar["end"]

    def bad(reason):
        return Facts(start, end, timeframe, "C", reason)

    if timeframe not in LIMITS or start >= end or start % MINUTE or end % MINUTE:
        return bad("INVALID_PERIOD")
    if end > as_of or bar.get("time_closed") is False or bar.get("source_confirmed") is not True:
        return bad("UNCONFIRMED")
    if bar.get("session_conflict") or bar.get("gap_before"):
        return bad("CALENDAR_CONFLICT")
    try:
        o, h, low, c = (Decimal(str(bar[k])) for k in ("open", "high", "low", "close"))
        if not all(x.is_finite() and x > 0 for x in (o, h, low, c)) or not (
            low <= o <= h and low <= c <= h
        ):
            return bad("INVALID_OHLC")
    except (InvalidOperation, KeyError):
        return bad("INVALID_OHLC")
    if expected is None or observed is None:
        if bar.get("complete") is True and bar.get("coverage_complete") is not False:
            count = bar.get("observed_minutes", 0)
            if count and bar.get("expected_minutes", count) == count:
                return Facts(start, end, timeframe, "A", "OK", count, count, (), True, True)
        return bad("EVIDENCE_MISSING")
    for seq in (expected, observed):
        if (
            not seq
            or any(t < start or t >= end or t % MINUTE for t in seq)
            or any(a >= b for a, b in zip(seq, seq[1:]))
        ):
            return bad("INVALID_MINUTES")
    seen = set(observed)
    if not seen.issubset(expected):
        return bad("CALENDAR_CONFLICT")
    if bar.get("observed_minutes", len(seen)) != len(seen) or bar.get(
        "expected_minutes", len(expected)
    ) != len(expected):
        return bad("REVISION_MISMATCH")
    gaps = []
    for minute in expected:
        if minute not in seen:
            if gaps and gaps[-1][1] == minute:
                gaps[-1] = gaps[-1][0], minute + MINUTE
            else:
                gaps.append((minute, minute + MINUTE))
    if not gaps:
        if not bar.get("complete") or bar.get("coverage_complete") is False:
            return bad("EVIDENCE_MISSING")
        return Facts(start, end, timeframe, "A", "OK", len(expected), len(seen), (), True, True)
    if bar.get("complete") or bar.get("coverage_complete"):
        return bad("REVISION_MISMATCH")
    total, consecutive = LIMITS[timeframe]
    bounded = (
        len(expected) >= 3
        and len(expected) - len(seen) <= total
        and all(b - a <= consecutive * MINUTE for a, b in gaps)
    )
    return Facts(
        start,
        end,
        timeframe,
        "B" if bounded else "C",
        "SPARSE" if bounded else "GAP_LIMIT",
        len(expected),
        len(seen),
        tuple(gaps),
        expected[0] in seen,
        len(expected) >= 3 and all(t in seen for t in expected[-3:]),
    )


def verify_session_identity(profile, identity):
    from ..calendar_profile import session_from
    from .domain import fail

    try:
        session = session_from(profile)
    except ValueError:
        fail("SOURCE_BINDING_CHANGED", "日历配置不可用")
    if session and any(
        getattr(session, k) != identity.get(k)
        for k in ("source", "channel", "environment", "provider_symbol", "account_scope")
    ):
        fail("SOURCE_BINDING_CHANGED", "日历证据与绑定行情来源不一致")


def source_context(db, binding, as_of):
    from sqlalchemy import select

    from ..storage import (
        CompositeInputEvent,
        CompositePreparation,
        CompositeRevision,
        HistoryVersion,
        Instrument,
        MarketComposite,
        MarketDataset,
        RealtimeMapping,
    )
    from .domain import fail

    revision = db.get(CompositeRevision, binding.revision_id)
    comp = db.get(MarketComposite, binding.composite_id)
    prep = db.get(CompositePreparation, binding.revision_id)
    if not (
        revision
        and prep
        and comp
        and revision.composite_id == comp.id
        and revision.history_version_id == binding.history_version_id
        and revision.mapping_id == binding.mapping_id
        and revision.rules["aggregation_calendar"] == binding.calendar
    ):
        fail("SOURCE_BINDING_CHANGED", "行情版本或日历不可用")
    history = db.get(HistoryVersion, revision.history_version_id)
    mapping = db.get(RealtimeMapping, revision.mapping_id)
    target = db.get(MarketDataset, mapping.target_dataset_id) if mapping else None
    inst = db.get(Instrument, target.instrument_id) if target else None
    if not history or not inst:
        fail("SOURCE_BINDING_CHANGED", "缺少历史或接续行情日历")
    profiles = (history.manifest.get("calendar_profile", {}), inst.calendar_profile)
    original = db.get(MarketDataset, history.dataset_id)
    if (
        not original
        or mapping.dataset_id != history.dataset_id
        or mapping.permission_scope != comp.permission_scope
    ):
        fail("SOURCE_BINDING_CHANGED", "历史与接续来源范围不一致")
    verify_session_identity(profiles[0], original.identity)
    verify_session_identity(profiles[1], target.identity)
    if not history.published_at or history.published_at > as_of:
        fail("ANALYSIS_INPUT_PENDING", "历史版本尚未发布")
    if prep.input_revision:
        created = db.scalar(
            select(CompositeInputEvent.created_at).where(
                CompositeInputEvent.revision_id == revision.id,
                CompositeInputEvent.input_revision == prep.input_revision,
            )
        )
        if created is None or created > as_of:
            fail("ANALYSIS_INPUT_PENDING", "评估时刻尚不可见此行情版本")
    return (
        comp.permission_scope,
        revision.seam,
        prep.input_revision,
        profiles,
        history.start,
        prep.confirmed_end,
    )


def read_quality(db, binding, bars, as_of, *, context=None, reconstruct=True, audit_calendar=False, minute_evidence=None):
    """Use the same seam and confirmed inputs as composite_series, in bounded batches."""
    from ..calendar_profile import closures_from
    from ..composite_series import period, read_window
    from ..domain import calendar_from, scheduled_open
    from ..live_window import lower_bound
    from ..storage import instant
    from .domain import fail

    scope, seam, version, profiles, origin, confirmed_end = context or source_context(
        db, binding, as_of
    )
    try:
        calendars = [
            (calendar_from(binding.calendar, p, explicit=True), closures_from(p)) for p in profiles
        ]
    except ValueError:
        fail("SOURCE_BINDING_CHANGED", "日历配置不可用")
    # Share only within the same SQL transaction; never reuse uncommitted observations.
    txn = db.get_transaction() if db is not None else None
    cache = {}
    if txn is not None:
        key = (
            txn,
            scope,
            binding.revision_id,
            binding.history_version_id,
            version,
            digest(profiles),
            audit_calendar,
            binding.timeframe,
        )
        store = db.info.setdefault("oms_quality_cache", {})
        if len(store) >= 16 or any(k[0] is not txn for k in store):
            store.clear()
        cache = store.setdefault(key, {})
    frame = binding.timeframe
    result = {}
    batches = []
    last = None
    for bar in bars:
        start, end = bar["start"], bar["end"]
        if (last is not None and start < last) or period(start, frame, binding.calendar) != (
            start,
            end,
        ):
            fail("ANALYSIS_INPUT_PENDING", "确认柱周期错误或重叠")
        last = end
        if (
            bar.get("composite_revision_id") != binding.revision_id
            or bar.get("input_revision") != version
            or bar.get("parent_version_id", binding.history_version_id)
            != binding.history_version_id
        ):
            result[start] = Facts(start, end, frame, "C", "REVISION_MISMATCH")
            continue
        watermark = max(seam, confirmed_end)
        cal, closures = calendars[1]
        if start < origin or (
            end > watermark
            and (
                not cal.session
                or not cal.session.reviewed_start
                <= instant(max(start, watermark))
                < instant(end)
                <= cal.session.reviewed_end
                or any(
                    scheduled_open(instant(t), cal, closures=closures)
                    for t in range(max(start, watermark), end, MINUTE)
                )
            )
        ):
            result[start] = Facts(start, end, frame, "C", "UNCONFIRMED")
            continue
        if audit_calendar:
            bar = dict(bar, complete=False, coverage_complete=False, session_conflict=False)
        facts = inspect_bar(bar, frame, as_of)
        result[start] = facts
        if not reconstruct or facts.reason != "EVIDENCE_MISSING":
            continue
        if start < origin:
            continue
        known = True
        for i, (a, b) in enumerate(((start, min(end, seam)), (max(start, seam), end))):
            session = calendars[i][0].session
            if a < b and not (
                session
                and session.reviewed_start <= instant(a)
                and instant(b) <= session.reviewed_end
            ):
                known = False
        if not known:
            result[start] = Facts(start, end, frame, "C", "CALENDAR_UNKNOWN")
            continue
        cached = cache.get(digest(bar))
        if cached and minute_evidence is None:
            result[start] = cached
            continue
        if not batches or end - batches[-1][0]["start"] > 4 * 86400000:
            batches.append([])
        batches[-1].append(bar)
    if not batches:
        return result
    for batch in batches:
        left, right = batch[0]["start"], batch[-1]["end"]
        try:
            page = read_window(
                db,
                binding.composite_id,
                "M1",
                left,
                right,
                revision_id=binding.revision_id,
                input_revision=version,
                now=as_of,
                permission_scope=scope,
                retained=right > seam and max(left, seam) < lower_bound(as_of),
            )
        except ValueError:
            continue
        if (page["input_revision"], page["history_version_id"], page["revision_id"]) != (
            version,
            binding.history_version_id,
            binding.revision_id,
        ):
            continue
        raw = page["bars"]
        if any(a["start"] >= b["start"] for a, b in zip(raw, raw[1:])):
            continue
        pos = 0
        for bar in batch:
            start, end = bar["start"], bar["end"]
            while pos < len(raw) and raw[pos]["start"] < start:
                pos += 1
            first = pos
            while pos < len(raw) and raw[pos]["start"] < end:
                pos += 1
            rows = raw[first:pos]
            if not rows or any(
                inspect_bar(r, frame, as_of).reason == "INVALID_OHLC"
                or not r["source_confirmed"]
                or (not r["complete"] and not (audit_calendar and r.get("session_conflict")))
                or (not audit_calendar and r.get("session_conflict"))
                or r["end"] != r["start"] + MINUTE
                for r in rows
            ):
                continue
            expected = []
            for t in range(start, end, MINUTE):
                cal, closures = calendars[int(t >= seam)]
                if scheduled_open(instant(t), cal, closures=closures):
                    expected.append(t)
            actual = (
                rows[0]["open"],
                max(Decimal(r["high"]) for r in rows),
                min(Decimal(r["low"]) for r in rows),
                rows[-1]["close"],
            )
            if any(
                Decimal(str(v)) != Decimal(str(bar[k]))
                for k, v in zip(("open", "high", "low", "close"), actual)
            ):
                continue
            if audit_calendar:
                complete = expected == [r["start"] for r in rows]
                bar = dict(bar, expected_minutes=len(expected), complete=complete,
                           coverage_complete=complete)
            result[start] = inspect_bar(
                bar, frame, as_of, expected=expected, observed=[r["start"] for r in rows]
            )
            if minute_evidence is not None and result[start].grade in ("A", "B"):
                minute_evidence[start] = dict(expected=expected, observed=[r["start"] for r in rows])
            cache[digest(bar)] = result[start]
    return result
