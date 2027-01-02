"""Immutable price pages and recorded events. No order or account mutations."""

import json
from typing import Literal

from pydantic import Field, model_validator
from sqlalchemy import select

from .. import storage as st
from ..capabilities.models import Input
from ..market_datasets import version_price_rows
from ..source_history_store import raw_chunk
from ..trading import models as m
from ..trading import schemas as s
from ..trading import service
from ..trading.domain import digest, fail

DAY = 86400000
HISTORY = {"H02": "历史报价与触价顺序"}
FACTS = {"H04": "实际启动与成交证据"}


class Replay(Input):
    account_id: s.Identifier
    mode: Literal["historical", "investigate"]
    plan_id: s.Identifier | None = None
    version: int | None = Field(None, gt=0)
    from_ms: int | None = Field(None, gt=0, strict=True)
    to_ms: int | None = Field(None, gt=0, strict=True)
    source_run_id: s.Identifier | None = None
    idempotency_key: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def bounds(self):
        if self.source_run_id:
            if any((self.plan_id, self.version, self.from_ms, self.to_ms)):
                raise ValueError("复现不能改动原区间或版本")
            return self
        if (
            not self.plan_id
            or not self.from_ms
            or not self.to_ms
            or not 0 < self.to_ms - self.from_ms <= 90 * DAY
        ):
            raise ValueError("请选择计划和最长 90 天的有效区间")
        if (self.mode == "historical") != bool(self.version):
            raise ValueError("历史推演指定版本，事实复查自动匹配当时版本")
        return self


def prices(db, version, left, right, frame="M1", calendar=None):
    """Only return fully closed bars. Verify duplicate rows across chunk boundaries."""
    from ..composite_series import period

    if right <= left or left < version.start or right > min(version.end, version.cursor):
        fail("INVALID_ARGUMENT", "超出已发布行情可用区间")
    chunks = db.scalars(
        select(st.HistoryChunk)
        .where(
            st.HistoryChunk.version_id == version.id,
            st.HistoryChunk.timeframe == frame,
            st.HistoryChunk.start < right,
            st.HistoryChunk.end > left,
        )
        .order_by(st.HistoryChunk.start)
    )
    seen = {}
    for chunk in chunks:
        for row in version_price_rows(json.loads(raw_chunk(db, chunk)), version.manifest):
            start = row["timestamp"]
            boundary, end = period(start, frame, calendar)
            if start != boundary or start < left or end > right or not row.get("complete"):
                continue
            bar = {k: row[k] for k in ("open", "high", "low", "close")}
            bar.update(
                start=start,
                end=end,
                source_confirmed=True,
                complete=True,
                time_closed=True,
            )
            if start in seen and seen[start] != bar:
                fail("HISTORY_CONFLICT", "同一时间存在不一致的历史价格")
            seen[start] = bar
    return [seen[t] for t in sorted(seen)]


def freeze_replay(db, acct, q):
    if q.to_ms > st.now_ms():
        fail("INVALID_ARGUMENT", "截止时间不能晚于当前时间")
    plan = db.get(m.Plan, q.plan_id)
    if not plan or plan.account_id != acct.id:
        fail("NOT_FOUND", "计划不可用")
    rev = (
        db.get(m.Revision, (q.plan_id, q.version))
        if q.version
        else db.scalar(
            select(m.Revision)
            .where(
                m.Revision.account_id == acct.id,
                m.Revision.plan_id == q.plan_id,
                m.Revision.approved_at < q.to_ms,
            )
            .order_by(m.Revision.approved_at.desc(), m.Revision.version.desc())
            .limit(1)
        )
    )
    if (q.version and not rev) or (rev and rev.account_id != acct.id):
        fail("NOT_FOUND", "修订不可用")
    step = next(iter(rev.spec.get("steps", [])), {}) if rev else {}
    symbol = step.get("intent", {}).get("symbol")
    data = dict(
        plan_id=plan.id,
        version=q.version,
        at=q.from_ms,
        until=q.to_ms,
        origin=q.mode,
        missing=[],
        digest=digest([plan.id, q.from_ms, q.to_ms, q.mode, q.version]),
        check=dict(symbol=symbol, checked_at=st.now_ms(), blockers=[]),
    )
    if q.mode == "investigate":
        data.update(recorded(db, acct, plan, q.from_ms, q.to_ms))
        return data
    signal = (step.get("condition") or {}).get("signal") or {}
    source = (
        db.get(st.CompositeRevision, signal["revision_id"]) if signal.get("revision_id") else None
    )
    if (
        not source
        or source.composite_id != signal.get("composite_id")
        or not signal.get("points")
        or not signal.get("trend_pending_v1")
    ):
        data["missing"].append("缺少已绑定趋势线修订")
        return data
    composite = db.get(st.MarketComposite, source.composite_id)
    instrument = db.get(st.Instrument, composite.instrument_id) if composite else None
    if (
        not instrument
        or instrument.symbol.replace("_", "").replace("/", "") != symbol
        or source.rules.get("symbol", symbol) != symbol
        or signal.get("mapping_id") not in (None, source.mapping_id)
        or signal.get("calendar") != source.rules.get("aggregation_calendar", instrument.calendar)
    ):
        fail("SOURCE_BINDING_CHANGED", "原计划品种或行情映射不一致")
    service.check_terminal(db, acct, source, symbol)
    version = db.get(st.HistoryVersion, source.history_version_id)
    if (
        not version
        or version.status != "published"
        or version.dataset_id != composite.dataset_id
        or signal.get("history_version_id") not in (None, version.id)
    ):
        data["missing"].append("原行情版本不可用")
        return data
    from ..composite_series import period

    earliest = max(
        period(p["start"], signal["timeframe"], signal["calendar"])[1] for p in signal["points"]
    )
    start = max(earliest, version.start)
    end = min(version.end, version.cursor)
    data["coverage_window"] = dict(start=start, end=end, frame="M1", source=version.id)
    if q.from_ms < start or q.to_ms > end:
        data["missing"].append("起点早于锚点收盘或超出原行情范围，请重新选择区间")
        return data
    bars = prices(db, version, q.from_ms, q.to_ms)
    gaps = [(a["end"], b["start"]) for a, b in zip(bars, bars[1:]) if a["end"] != b["start"]]
    if bars and bars[0]["start"] > q.from_ms:
        gaps.insert(0, (q.from_ms, bars[0]["start"]))
    if bars and bars[-1]["end"] < q.to_ms:
        gaps.append((bars[-1]["end"], q.to_ms))
    data["coverage_window"].update(
        count=len(bars), gaps=len(gaps), first_gap=gaps[0] if gaps else None
    )
    if not bars:
        data["missing"].append("该区间没有已确认分钟柱")
    else:
        data["bars_sample"] = bars[:1] + (bars[-1:] if len(bars) > 1 else [])
    return data


def recorded(db, acct, plan, left, right):
    """Use observation time for availability. Occurrence time is separate evidence."""
    events = db.scalars(
        select(m.Event)
        .where(
            m.Event.account_id == acct.id,
            m.Event.plan_id == plan.id,
            m.Event.observed_at >= left,
            m.Event.observed_at < right,
        )
        .order_by(m.Event.observed_at, m.Event.id)
        .limit(1001)
    ).all()
    if len(events) > 1000:
        fail("LIMIT", "区间内事件超过 1000 条，请缩短时间范围")
    cmd_ids = {e.command_id for e in events if e.command_id}
    cmds = {
        c.id: c
        for c in db.scalars(
            select(m.Command).where(
                m.Command.account_id == acct.id,
                m.Command.plan_id == plan.id,
                m.Command.id.in_(cmd_ids),
            )
        )
    }
    versions = db.execute(
        select(m.Revision.version, m.Revision.approved_at)
        .where(
            m.Revision.plan_id == plan.id,
            m.Revision.account_id == acct.id,
            m.Revision.approved_at < right,
        )
        .order_by(m.Revision.approved_at, m.Revision.version)
    ).all()
    assignments = db.execute(
        select(
            m.Position.ticket,
            m.Assignment.version,
            m.Assignment.started_at,
            m.Assignment.ended_at,
        )
        .join(
            m.Position,
            (m.Position.id == m.Assignment.position_id)
            & (m.Position.account_id == m.Assignment.account_id),
        )
        .where(
            m.Assignment.account_id == acct.id,
            m.Assignment.plan_id == plan.id,
            m.Assignment.started_at < right,
            (m.Assignment.ended_at.is_(None)) | (m.Assignment.ended_at > left),
        )
    ).all()
    entries = []
    tickets = {}
    actions = {}
    for e in events:
        cmd = cmds.get(e.command_id)
        command = cmd.payload if cmd and isinstance(cmd.payload, dict) else {}
        payload = e.payload if isinstance(e.payload, dict) else {}
        result = payload.get("evidence") or payload.get("result") or {}
        if not isinstance(result, dict):
            result = {}
        order = payload.get("order") or result.get("order") or {}
        if not isinstance(order, dict):
            order = {}
        ticket = order.get("ticket") or (command.get("ticket") if cmd else None)
        if not isinstance(ticket, (int, str)):
            ticket = None
        at = e.observed_at
        entries.append(
            dict(
                at=at,
                occurred_at=e.occurred_at,
                kind=e.kind,
                control=payload.get("control"),
                version=cmd.version
                if cmd
                else payload.get("version")
                or next((v for v, t in reversed(versions) if t <= at), None),
                command=actions.setdefault(e.command_id, len(actions) + 1) if cmd else None,
                action=command.get("action") if cmd else None,
                price=command.get("price") if cmd else None,
                code=payload.get("code") or result.get("code"),
                verified=result.get("broker_verified") is True,
                ticket=tickets.setdefault(str(ticket), len(tickets) + 1) if ticket else None,
                status=order.get("status"),
                fill=order.get("open_price"),
                lots=order.get("lots"),
                symbol=order.get("symbol") or (command.get("symbol") if cmd else None),
            )
        )
    for item in entries:
        for key, value in item.items():
            if (
                not isinstance(value, (str, int, float, bool))
                or isinstance(value, str)
                and len(value) > 64
            ):
                item[key] = None
    for a, b in zip(entries, entries[1:]):
        if a["at"] == b["at"]:
            a["unordered"] = b["unordered"] = True
    return dict(
        records=entries,
        versions=[dict(version=v, approved_at=t) for v, t in versions],
        assignments=[
            dict(
                ticket=tickets.get(str(ticket)),
                version=v,
                started_at=a,
                ended_at=b if b and b < right else None,
            )
            for ticket, v, a, b in assignments
        ],
    )


def analyze(data):
    from .verdict import case, summarize

    if data["origin"] == "historical":
        if "ticks" in data:
            return summarize([ordered_ticks(data)])
        evidence = [
            dict(at=b["end"], kind="M1", price=b["close"]) for b in data.get("bars_sample", [])
        ]
        result = case(
            "H02",
            "unknown",
            "仅有分钟柱，缺少连续 Bid/Ask、当时交易能力和成交顺序，无法判定是否成交",
            evidence,
        )
        result["title"] = HISTORY["H02"]
    else:
        records = data["records"]
        outcome, reason = diagnose(records, data["assignments"])
        result = case("H04", outcome, reason, records)
        result["title"] = FACTS["H04"]
    return summarize([result])


def diagnose(records, assignments):
    if not records:
        return "unknown", "区间内缺少原始事件，不能断言计划未启动"
    kinds = {r["kind"] for r in records}
    if any(
        r.get("code") in ("STOP_DISTANCE", "PRICE_STEP", "PENDING_DISTANCE", "INVALID_STOPS")
        for r in records
    ):
        return "failed", "原始记录显示价格或挂单距离不合法"
    if any(r.get("unordered") for r in records):
        return "unknown", "事件观测时间相同，先后顺序无法确认"
    commands = {r["command"] for r in records if r.get("command")}
    for ident in commands:
        chain = [r for r in records if r.get("command") == ident]
        if any(r["kind"] == "command_unknown" for r in chain) and not any(
            r["kind"] in ("command_succeeded", "command_rejected") for r in chain
        ):
            return "unknown", "存在未决指令，无法确认撤换或成交结果"
    if "command_rejected" in kinds:
        return "failed", "存在明确拒绝，请查看对应原指令与回执"
    if "broker_entry_filled" in kinds:
        if any(
            r.get("ticket")
            and a.get("ticket") == r["ticket"]
            and a["version"] == r.get("version")
            and a["started_at"] <= r["at"]
            and (not a["ended_at"] or a["ended_at"] > r["at"])
            for r in records
            if r["kind"] == "broker_entry_filled"
            for a in assignments
        ):
            return "unknown", "成交时该计划有管理记录，缺连续双边报价，不能还原触价先后"
        return "unknown", "有成交记录，缺少对应持仓管理证据"
    if any(r.get("verified") and r.get("status") == "pending" for r in records):
        return "unknown", "券商确认在挂，缺连续触发侧报价或成交记录"
    if "command_dispatched" in kinds:
        return "unknown", "已派发，区间内没有可核实的挂单确认"
    if any(r.get("control") == "activate" for r in records):
        return "unknown", "已启动，未找到有效挂单证据"
    return "unknown", "未找到完整启动及挂单证据"


def ordered_ticks(data):
    """Accept only an internally frozen historical contract and certified sequence."""
    from .scenarios import scenario
    from .verdict import case, public_trace

    def result(outcome, reason, trace=None):
        from .performance import performance

        stats = (
            performance(
                trace,
                data["until"],
                risk=data.get("initial_risk"),
                settlements=data.get("settlements"),
                complete=outcome == "passed",
            )
            if trace
            else None
        )
        return dict(
            case("H02", outcome, reason, public_trace(trace or [])),
            title=HISTORY["H02"],
            performance=stats,
        )

    start, end = data["at"], data["until"]
    ticks = data["ticks"]
    if (
        not ticks
        or ticks[0].get("at") != start
        or data.get("confirmed_until", 0) < end
        or data.get("terms_as_of", end) > start
        or any(b["end"] > start for b in data["bars"])
        or not data.get("sequence_complete")
    ):
        return result("unknown", "起点、覆盖区间或历史合约缺乏证明")
    first = ticks[0]
    if not first.get("bid") or not first.get("ask") or type(first.get("sequence")) is not int:
        return result("unknown", "起点缺少双边报价或可核验序号")
    with scenario(dict(data, quote=first)) as run:
        if run.tape.at != start:
            return result("unknown", "起点不在已核实的交易时段")
        run.initialize()
        last = first
        for tick in ticks[1:]:
            if tick["at"] >= end:
                break
            if (
                not tick.get("bid")
                or not tick.get("ask")
                or tick["at"] < last["at"]
                or tick.get("sequence") != last["sequence"] + 1
            ):
                return result(
                    "unknown", f"报价侧或顺序缺失，最后可证实时刻 {last['at']}", run.trace
                )
            run.tape.advance(tick["at"])
            run.tape.quote(run.symbol, tick["bid"], tick["ask"])
            run.record()
            last = tick
        orders = run.trace[-1]["orders"]
        if not orders or any(o["status"] not in ("pending", "position", "closed") for o in orders):
            return result("unknown", "未能确认挂单或最终票据状态", run.trace)
        held = sum(o["status"] == "position" for o in orders)
        closed = sum(o["status"] == "closed" for o in orders)
        if not held + closed:
            return result("not_triggered", "截至区间结束仍在挂，未成交", run.trace)
        if any(o["status"] == "position" and not o["sl"] for o in orders):
            return result("failed", "截止时存在未保护持仓", run.trace)
        return result(
            "passed", f"已按报价顺序模拟，截止持仓 {held} 票，已平 {closed} 票，未强平", run.trace
        )
