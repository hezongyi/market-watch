"""Server-owned admission, geometry and evidence for supervised close entry only."""

from decimal import Decimal

from ..capabilities.context import CapabilityError
from ..storage import Preference
from .candle_quality import (
    BOUNDED,
    LIMITS,
    STRICT,
    assess,
    policy_digest,
    read_quality,
    source_context,
)
from .domain import digest, fail
from .schemas import EntryQuality

SYMBOLS = {"EURUSD", "XAUUSD", "USDCAD"}


def eligible(acct, step):
    s = step.condition.signal
    return (
        acct.identity.get("environment") == "demo"
        and s
        and s.timeframe in LIMITS
        and step.intent.symbol in SYMBOLS
        and s.basis in ("trend", "price")
        and step.intent.order_type in ("buy", "sell")
        and not s.multiplier
    )


def grant_key(acct, plan_id, step):
    s = step.condition.signal
    return "oms.candle-quality." + digest(
        [
            acct.id,
            acct.identity["environment"],
            plan_id,
            step.intent.symbol,
            s.composite_id,
            s.revision_id,
            s.timeframe,
            s.basis,
        ]
    )


def grant(db, acct, plan_id, step, at):
    if not eligible(acct, step) or not plan_id:
        return None
    row = db.get(Preference, grant_key(acct, plan_id, step), populate_existing=True)
    if not row or not isinstance(row.value, dict):
        return None
    cfg = row.value
    policy = cfg.get("policy")
    if (
        policy not in (STRICT, BOUNDED)
        or cfg.get("enabled") is not True
        or type(cfg.get("until")) is not int
        or at >= cfg["until"]
        or cfg.get("policy_hash") != policy_digest(policy, step.condition.signal.timeframe)
        or not isinstance(cfg.get("replay"), str)
        or not cfg["replay"].strip()
        or cfg.get("reviewed") is not True
    ):
        return None
    return policy


def require_grant(db, acct, step, at, plan_id=None):
    source = step.condition.signal
    binding = source.quality if source else None
    if not binding:
        return
    if binding.policy == "unverified":
        fail("QUALITY_UNVERIFIED", "行情依据待核验，请重新保存草稿后审阅")
    if (
        (plan_id is not None and binding.plan_id != plan_id)
        or binding.policy_hash != policy_digest(binding.policy, source.timeframe)
        or grant(db, acct, binding.plan_id, step, at) != binding.policy
    ):
        fail("QUALITY_DISABLED", "当前计划的行情策略未获准或已停用，请重新审阅")


def dispatch_limit(db, acct, cmd, rev, at):
    from .schemas import PlanSpec

    logical_id = cmd.step_id
    first = (rev.spec.get("steps") or [{}])[0]
    from .order_target import tracked_entry
    if cmd.payload.get("gtc"):
        logical_id = first["id"]
    elif tracked_entry(first) and cmd.payload["action"] == "open":
        from .order_target import entry_command
        current = entry_command(db, cmd.plan_id, cmd.version, first["id"])
        if current and current.id == cmd.id:
            logical_id = first["id"]
    for item in rev.spec.get("steps", []):
        signal = (item.get("condition") or {}).get("signal") or {}
        if item.get("id") == logical_id and signal.get("quality"):
            step = next(s for s in PlanSpec.model_validate(rev.spec).steps if s.id == logical_id)
            require_grant(db, acct, step, at, cmd.plan_id)
            row = db.get(
                Preference,
                grant_key(acct, cmd.plan_id, step),
                with_for_update=True,
                populate_existing=True,
            )
            require_grant(db, acct, step, at, cmd.plan_id)
            return min(cmd.expires_at, row.value["until"])
    return cmd.expires_at


def quality_error(reason, start=None, gaps=()):
    raise CapabilityError(
        "ANALYSIS_INPUT_PENDING",
        {
            "TAIL_MISSING": "收盘前的必要分钟尚未确认",
            "OPEN_MISSING": "开盘分钟尚未确认",
            "EXTREME_UNVERIFIED": "缺失分钟可能影响最高或最低价，请重选锚点或等待补齐",
            "MISSING_PERIOD": "趋势线区间缺少应交易的整根 K 线",
            "ATR_COVERAGE": "等待 ATR14 所需的完整行情",
            "GAP_LIMIT": "分钟缺口超出批准范围",
            "EVIDENCE_MISSING": "暂时无法核对分钟覆盖",
            "CALENDAR_CONFLICT": "交易日历与行情冲突",
        }.get(reason, "等待确认行情"),
        context={
            "quality_reason": reason,
            "bar_start": start,
            "gap": list(gaps[0]) if gaps else None,
        },
    )


def check_interval(db, source, bars, at, policy, *, latest=True, context=None):
    """Validate only the effective interval. Never remove an intervening candle."""
    from ..composite_series import period
    from .entry_signal import periods

    if len(bars) < (2 if source.points else 1):
        quality_error("MISSING_PERIOD")
    if source.points and bars[0]["start"] != source.points[0].start:
        fail("DRAWING_BINDING_CHANGED", "趋势线起点无法核对")
    for a, b in zip(bars, bars[1:]):
        if a["end"] != b["start"] and next(periods(db, source, a["end"], b["start"]), None):
            quality_error("MISSING_PERIOD", a["end"])
    if latest and next(
        periods(db, source, bars[-1]["end"], period(at, source.timeframe, source.calendar)[0]), None
    ):
        quality_error("MISSING_PERIOD", bars[-1]["end"])
    ctx = context or source_context(db, source, at)
    # Never reconstruct an unbounded history of sparse minutes on the trading thread.
    sparse_rows = [b for b in bars if not b.get("complete")]
    if policy == BOUNDED and len(sparse_rows) > 8:
        quality_error("RECONSTRUCTION_LIMIT", sparse_rows[0]["start"])
    facts = read_quality(db, source, bars, at, context=ctx, reconstruct=policy == BOUNDED)
    marks = {p.start: p.field for p in source.points}
    if not marks.keys() <= facts.keys():
        fail("DRAWING_BINDING_CHANGED", "趋势线锚点缺失")
    sparse = []
    for i, bar in enumerate(bars):
        item = facts[bar["start"]]
        purposes = [marks.get(item.start, "index")]
        if i >= len(bars) - (2 if marks else 1):
            purposes.append("close")
        for purpose in purposes:
            result = assess(item, purpose, policy)
            if not result.allowed:
                quality_error(result.reason, item.start, item.gaps)
        if item.grade == "B":
            sparse.append((item.start, item.gaps))
    starts = list(facts)
    distance = starts.index(source.points[1].start) if marks else None
    calendar_hash = digest([source.calendar, ctx[1], ctx[3]])
    geometry = digest(
        [
            source.composite_id,
            source.revision_id,
            source.mapping_id,
            source.history_version_id,
            source.timeframe,
            calendar_hash,
            distance,
            [p.model_dump() for p in source.points],
        ]
    )
    bound = source.quality
    if bound and (
        bound.basis_hash != geometry
        or bound.calendar_hash != calendar_hash
        or bound.anchor_distance != distance
    ):
        fail("SOURCE_BINDING_CHANGED", "已批准的趋势线或日历已变化，请重新审阅")
    return dict(
        calendar_hash=calendar_hash,
        anchor_distance=distance,
        basis_hash=geometry,
        sparse=len(sparse),
        input_revision=ctx[2],
        ordinal=len(starts) - 1,
        interval_hash=digest([starts, sparse]),
    )


def watch_rows(db, source, symbol, at, boundary, account_id, context, *, tail):
    """Share only raw observation rows in one transaction and decision tick."""
    from sqlalchemy import select

    from ..storage import CompositePreparation as Prep
    from .managed_exit import candles, candles_covering

    def load():
        if tail:
            return candles(db, source, symbol, at, 2, before=boundary)
        return candles_covering(db, source, symbol, boundary, source.points[0].start)

    if not account_id or not (tx := db.get_transaction()):
        return load()
    stamp = db.execute(
        select(Prep.input_revision, Prep.confirmed_end).where(
            Prep.revision_id == source.revision_id
        )
    ).one_or_none()
    if stamp != (context[2], context[5]):
        fail("ANALYSIS_INPUT_PENDING", "行情修订已变化，等待重新核验")
    batch = db.info.get("oms_watch_pages")
    if not batch or batch[:2] != (tx, at):
        batch = db.info["oms_watch_pages"] = (tx, at, {})
    pages = batch[2]
    key = (
        account_id,
        symbol,
        source.composite_id,
        source.revision_id,
        source.mapping_id,
        source.history_version_id,
        source.calendar,
        source.timeframe,
        digest(context),
        boundary,
        tail,
    )
    rows = pages.get(key)
    if rows and (tail or rows[0]["start"] <= source.points[0].start):
        return rows
    rows = load()
    if (
        rows
        and len(rows) <= 2048
        and all(
            r.get("input_revision") == context[2]
            and r.get("composite_revision_id") == source.revision_id
            for r in rows
        )
    ):
        if len(pages) >= 4:
            pages.pop(next(iter(pages)))
        pages[key] = rows
    return rows


def _batch_context(db, source, at, account_id):
    # Only immutable binding facts are shared. watch_rows still checks the
    # live input revision and confirmed watermark for every individual read.
    tx = db.get_transaction() if db is not None else None
    if not tx:
        return source_context(db, source, at)
    batch = db.info.get("oms_binding_context")
    if not batch or batch[:2] != (tx, at):
        batch = db.info["oms_binding_context"] = (tx, at, {})
    contexts = batch[2]
    key = (account_id, source.composite_id, source.revision_id, source.history_version_id,
           source.mapping_id, source.calendar, source.timeframe)
    if key not in contexts:
        if len(contexts) >= 16:
            contexts.clear()
        contexts[key] = source_context(db, source, at)
    return contexts[key]


def evaluate(db, source, symbol, at, policy, *, latest=True, cutoff=None, account_id=None):
    from .managed_exit import trend_price

    boundary = cutoff if cutoff is not None else at
    ctx = _batch_context(db, source, at, account_id) if account_id else None
    rows = watch_rows(db, source, symbol, at, boundary, account_id, ctx, tail=not source.points)
    bars = [r for r in rows if r["start"] >= source.points[0].start] if source.points else rows[-1:]
    proof = check_interval(db, source, bars, at, policy, latest=latest, context=ctx)
    if cutoff is not None and bars[-1]["end"] != cutoff:
        quality_error("MISSING_PERIOD", cutoff)
    if not source.points:
        return None, bars[-1], None, Decimal(source.base), proof
    current = trend_price(bars, source.points)
    prior = (
        trend_price(bars[:-1], source.points)
        if bars[-2]["start"] >= source.points[1].start
        else None
    )
    return bars[-2], bars[-1], prior, current, proof


def bind_policy(db, source, symbol, at, policy, plan_id):
    _, _, _, level, proof = evaluate(db, source, symbol, at, policy)
    stamp = EntryQuality(
        plan_id=plan_id,
        policy=policy,
        policy_hash=policy_digest(policy, source.timeframe),
        **{k: proof[k] for k in ("calendar_hash", "anchor_distance", "basis_hash")},
    )
    return level, stamp.model_dump(exclude_none=True)


def review(db, acct, plan_id, step, at):
    from .order_target import contract, price

    source = step.condition.signal
    if not source.quality:
        return
    require_grant(db, acct, step, at, plan_id)
    _, _, _, level, _ = evaluate(db, source, step.intent.symbol, at, source.quality.policy)
    if Decimal(
        price(level, contract(acct, step.intent), up=source.direction == "above")
    ) != Decimal(step.intent.price):
        fail("QUALITY_CHANGED", "最新参考线值已变化，请重新保存并审阅")


def atr_evidence(db, source, sample, at):
    from ..storage import CompositeRevision
    from .inputs import confirmed_page

    end = sample["bar"]["end"]
    page = confirmed_page(db, db.get(CompositeRevision, source.revision_id), source, end, at)
    rows = page["bars"][-15:]
    if (
        page["history_revision"] != sample["history_revision"]
        or page["input_revision"] != sample["input_revision"]
        or len(rows) != 15
        or rows[-1]["end"] != end
    ):
        quality_error("ATR_COVERAGE")
    from .entry_signal import periods

    for a, b in zip(rows, rows[1:]):
        if a["end"] != b["start"] and next(periods(db, source, a["end"], b["start"]), None):
            quality_error("ATR_COVERAGE", a["end"])
    # OBSERVED keeps its full seed. Until separately admitted, no sparse
    # extremes are accepted in this TR window, even for a B-grade close.
    facts = read_quality(db, source, rows, at, reconstruct=False)
    for f in facts.values():
        if not assess(f, "atr", STRICT).allowed:
            quality_error("ATR_COVERAGE", f.start)
    return digest(
        [
            source.history_version_id,
            sample["algorithm"],
            sample["atr"],
            [[r[k] for k in ("start", "high", "low", "close")] for r in rows],
        ]
    )


def bind_draft(db, acct, row, step, body, at, bind):
    """Only a new, unapproved demo signal may be persisted without verified prices."""
    from .schemas import EntryQuality

    submitted = body["condition"]["signal"]
    submitted.pop("quality", None)
    try:
        bind(db, acct, step, body, at, row.id)
    except CapabilityError as error:
        if (
            row.approved_version
            or row.state != "draft"
            or not eligible(acct, step)
            or error.code not in {"ANALYSIS_INPUT_PENDING", "DRAWING_BINDING_CHANGED"}
        ):
            raise
        reason = error.context.get("quality_reason", error.code)
        body["condition"]["signal"]["quality"] = EntryQuality(
            plan_id=row.id,
            policy="unverified",
            policy_hash="pending",
            reason=reason,
            bar_start=error.context.get("bar_start"),
        ).model_dump(exclude_none=True)
