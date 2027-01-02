"""Freeze a single verified touch lifecycle. Never infer assignments from totals."""

from decimal import Decimal

from sqlalchemy import select

from ..storage import Preference
from ..trading import models as m
from ..trading import schemas as s
from ..trading.domain import digest
from ..trading.entry_preparation import prepared
from ..trading.execution_inputs import ApprovedHistory
from .example import ACCOUNT

# New ORM columns and unrecognized JSON extensions never enter the frozen input.
TABLES = {
    m.Plan: "id account_id version approved_version state",
    m.Revision: "plan_id version account_id created_at approved_at",
    m.PlanControl: "plan_id account_id sequence facts",
    Preference: "key value",
    m.ConditionState: "plan_id version step_id evidence",
    m.Command: "id account_id plan_id version step_id payload state generation expires_at updated_at result",
    m.TradingGroup: "id account_id symbol direction budget adds",
    m.Position: "id account_id group_id source_plan_id origin_key anchor remaining_lots ticket status",
    m.Assignment: "account_id position_id generation plan_id version started_at ended_at",
    m.PositionOrder: "id account_id position_id command_id ticket previous_ticket symbol opened facts",
    m.RuleRun: "id account_id rule_id target_id ordinal plan_id version original_version position_id generation command_id evidence",
}
FACT_KEYS = frozenset(
    """
changed_at started_version cancel_entry cancel_attempt mode pending_policy started_at watch_v1
invalidation terminal action anchor broker_time close_price close_time cmd command_id commission
confirmed consumed evaluated_at expiration filled gtc last_confirmed_at latest lots max_deviation
max_loss_usd max_spread open_price open_time order_type parts portion_basis position_id price profit
replace rule_version seq sl status swap symbol target ticket touch tp triggered valuation worst_risk
broker_verified journal_recovered order remaining_lots account_risk add alias available broker_bid
budget capture_parent comparison coordination estimated_at execution_deadline fee_basis fee_per_lot_usd
flatten group index limiting_factor line loss_per_lot_usd observed_at offset parent period_end period_start
reference_end revision_id source_bid stop_distance touch_part trend trigger_evidence modify prior_modify
cancel refused breach resizing cursor threshold quote_side source exit_triggered code retryable
previous_ticket remaining_ticket tickets pending_tickets expected_order_hash direction generation
""".split()
)


def capture(db, acct, row, data, *, namespace="", quick=False):
    from ..capabilities.context import CapabilityError
    from ..trading.watch_scope import current

    try:
        scope = current(db, row)
    except CapabilityError:
        data["missing"].append("部分成交保护授权待核实")
        return
    if scope:
        data["missing"].append("部分成交使用独立保护版本，无法按母版验证")
        return
    positions = db.scalars(
        select(m.Position).where(
            m.Position.account_id == acct.id, m.Position.source_plan_id == row.id
        )
    ).all()
    position_ids = {p.id for p in positions}
    assigned = db.scalars(
        select(m.Assignment).where(
            m.Assignment.account_id == acct.id, m.Assignment.plan_id == row.id
        )
    ).all()
    if any(x.position_id not in position_ids for x in assigned):
        data["missing"].append("持仓涉及转交，无法独立恢复")
        return
    orders = acct.snapshot["orders"]
    by_ticket = {o["ticket"]: o for o in orders}
    for pos in positions:
        if pos.status == "closed":
            continue
        actual = by_ticket.get(pos.ticket)
        if (
            not actual
            or actual["status"] != "position"
            or Decimal(actual["lots"]) != Decimal(pos.remaining_lots)
            or not any(
                a.position_id == pos.id and a.ended_at is None and a.version == row.approved_version
                for a in assigned
            )
        ):
            data["missing"].append("票据余量或归属不一致")
            return
    commands = db.scalars(
        select(m.Command).where(m.Command.plan_id == row.id, m.Command.account_id == acct.id)
    ).all()
    tickets = {p.ticket for p in positions}
    tickets.update(
        o["ticket"] for c in commands if (o := (c.result or {}).get("order")) and o.get("ticket")
    )
    if not set(by_ticket).intersection(tickets) or len(orders) != len(by_ticket):
        data["missing"].append("存在未归属票据或没有可复核的在挂、持仓")
        return
    preparation = prepared(db, row)
    if not preparation or not preparation.value.get("started_at"):
        data["missing"].append("缺少已启动的入场准备记录")
        return
    groups = {p.group_id for p in positions}
    rows = (
        [row],
        [db.get(m.Revision, (row.id, row.approved_version))],
        db.scalars(select(m.PlanControl).where(m.PlanControl.plan_id == row.id)),
        [preparation],
        db.scalars(
            select(m.ConditionState).where(
                m.ConditionState.plan_id == row.id, m.ConditionState.version == row.approved_version
            )
        ),
        commands,
        db.scalars(select(m.TradingGroup).where(m.TradingGroup.id.in_(groups))),
        positions,
        assigned,
        db.scalars(
            select(m.PositionOrder).where(
                m.PositionOrder.position_id.in_(position_ids), m.PositionOrder.archive_id.is_(None)
            )
        ),
        db.scalars(select(m.RuleRun).where(m.RuleRun.plan_id == row.id)),
    )
    mapping = {t: f"virtual-{namespace}{i + 1}" for i, t in enumerate(sorted(tickets))}
    markers = {"MW:" + c.id[:20] for c in commands if c.payload.get("action") == "open"}

    def clean(x, key=None):
        if isinstance(x, list):
            return [clean(v, key) for v in x]
        if isinstance(x, dict):
            return {
                mapping.get(k, k): clean(v, k)
                for k, v in x.items()
                if k in FACT_KEYS or (k == "comment" and isinstance(v, str) and v in markers)
            }
        if isinstance(x, str):
            if x == acct.id:
                return ACCOUNT
            if key in (
                "ticket",
                "previous_ticket",
                "remaining_ticket",
                "tickets",
                "pending_tickets",
            ):
                return mapping.get(x, x)
        return x

    facts = {}
    for table, items in zip(TABLES, rows, strict=True):
        records = facts[table.__tablename__] = []
        for item in items:
            fields = {k: clean(getattr(item, k), k) for k in TABLES[table].split()}
            if table is Preference and "history_gaps" in item.value:
                try:
                    fields["value"].update(ApprovedHistory.read(item.value).fields())
                except (ValueError, TypeError):
                    from ..trading import touch

                    issue = "审批历史缺口记录无效，请核对原计划"
                    progress = touch.progress(db, acct, row) if quick else None
                    parts = progress["orders"] if progress else []
                    held = {p.ticket for p in positions if p.status == "open"}
                    if (
                        not held
                        or not parts
                        or held != tickets.intersection(by_ticket)
                        or any(p["status"] not in {"position", "closed"} for p in parts)
                        or held != {p["ticket"] for p in parts if p["status"] == "position"}
                        or data["missing"]
                    ):
                        data["missing"].append(issue)
                        return
                    data["check"]["entry_history_issue"] = issue
            if table is m.Command:
                fields["intent_hash"] = digest(fields["payload"])
                fields["request_id"] = "simulation-" + fields["id"]
            records.append(fields)
    if any(c["version"] != row.approved_version for c in facts[m.Command.__tablename__]):
        data["missing"].append("存在跨修订票据，需核对版本链")
        return
    data["current"] = dict(
        facts=facts,
        sequence=acct.sequence,
        orders=[
            clean(s.Order.model_validate(o).model_dump(exclude_none=True))
            for o in orders
            if o["ticket"] in tickets
        ],
        history=[
            clean(s.Order.model_validate(o).model_dump(exclude_none=True))
            for o in acct.snapshot.get("history", [])
            if o["ticket"] in tickets
        ],
    )

    return tickets.intersection(by_ticket)


def rolling_issue(data):
    current = data.get("current")
    check = data.get("check", {})
    if not current or not check.get("watch_history"):
        return None
    basis = current["facts"][Preference.__tablename__][0]["value"]
    return ApprovedHistory.read(basis).issue(
        check.get("history_gaps"), required=basis.get("watch_v1")
    )


def restore(db, data, spec):
    for table in TABLES:
        for record in data["facts"][table.__tablename__]:
            fields = dict(record)
            if table == m.Plan:
                fields["version"] = fields["approved_version"]
            if table == m.Revision:
                fields.update(spec=spec, digest=digest(spec))
            db.add(table(**fields))
        db.flush()
