"""One approved entry, one allocation and durable broker facts per ticket."""

from decimal import ROUND_CEILING
from decimal import Decimal as D

from sqlalchemy import select

from ..config import settings
from . import models as m
from .domain import ACTIVE, fail
from .positions import current_openings, same_order
from .reconciliation import matches


def enabled(acct):
    from .watch_policy import live_watch

    if getattr(acct, "identity", {}).get("environment") == "live":
        return live_watch(acct)
    return acct.id in settings.oms_touch_accounts


def require_gateway(acct):
    if acct.snapshot.get("gateway_workflow") not in (12, 13, 14):
        fail("CLIENT_UPDATE_REQUIRED", "等待支持分票的交易网关")


def require_gtc(acct):
    require_gateway(acct)
    from .pending_capabilities import ticket_identity

    snap = acct.snapshot
    if not (
        ticket_identity(snap)
        and snap.get("pending_gtc_v1") is True
        and snap.get("file_pending_gtc_v1") is True
    ):
        fail("GTC_UNVERIFIED", "等待 MT4 终端和桥接核实长期挂单能力")


def admit(acct, spec, *, draft=False, previous=None):
    from .watch_policy import validate, workflow_allowed
    if spec.touch and not workflow_allowed(acct, True):
        fail("TOUCH_UNAVAILABLE", "当前账户未获得完整的触价值守授权")
    validate(acct, spec, previous)
    if not enabled(acct) and any(s.condition.scale and s.condition.scale.parts for s in spec.steps):
        fail("TOUCH_UNAVAILABLE", "当前账户没有开放分票加仓")
    if spec.touch:
        if not enabled(acct):
            fail("TOUCH_UNAVAILABLE", "当前账户尚未开放新版触价入场")
        if not draft:
            require_gtc(acct)
    elif acct.id in settings.oms_touch_accounts and any(
        s.intent.action == "open" and not (s.condition.scale and s.condition.scale.parts)
        for s in spec.steps
    ):
        fail("TOUCH_ONLY", "请用新版触价挂单重新审阅。即时市价请用订单页＋")


def allocate(lots, parts, rule):
    step = D(rule["lot_step"])
    total = D(lots)
    if total <= 0 or total % step or total > D(rule["lot_max"]) or not 1 <= parts <= 10:
        fail("LOT_STEP", "请核对下单份数、总手数和合约步长")
    minimum = int((D(rule["lot_min"]) / step).to_integral_value(rounding=ROUND_CEILING))
    units = int(total / step)
    count = min(parts, units // minimum)
    if not count:
        fail("SHARE_UNEXECUTABLE", "手数不足最小一份")
    base, extra = divmod(units, count)
    return [format(step * (base + int(i >= count - extra)), "f") for i in range(count)]


def _confirmed_order(cmd):
    result = cmd.result if cmd and cmd.state == "succeeded" else None
    return result.get("order") if result and result.get("broker_verified") is True else None


def _pending_matches(original, live, part, commands):
    """Only a successful OMS amendment may change the confirmed pending price."""
    expected = original
    for key in ("modify", "prior_modify"):
        if not part.get(key):
            continue
        change = commands.get(part[key])
        if (
            not change
            or change.payload.get("action") != "modify"
            or change.payload.get("ticket") != original["ticket"]
            or change.state == "unknown"
        ):
            return False
        if change.state != "succeeded":
            continue
        expected = _confirmed_order(change)
        if (
            not expected
            or expected["status"] != "pending"
            or not matches(original, expected)
            or D(expected["open_price"]) != D(change.payload["price"])
        ):
            return False
        break
    return (
        live.get("gtc") is True
        and live.get("expiration") is None
        and D(live["open_price"]) == D(expected["open_price"])
        and all(D(live[k]) == D(original[k]) for k in ("lots", "sl", "tp"))
    )


def _quantity(order, requested, filled, history, *, complete):
    """Partial execution is distinct from a later partial exit of a full fill."""
    remainder = requested - filled
    if remainder == 0:
        if any(o["status"] == "cancelled" for o in history):
            return "unknown", {"ticket": order["ticket"]}
        return order["status"], order
    if not 0 < filled < requested:
        return "unknown", {"ticket": order["ticket"]}
    summary = dict(
        order,
        filled_lots=format(filled, "f"),
        position_lots=order["lots"] if order["status"] == "position" else "0",
    )
    cancelled = [o for o in history if o["status"] == "cancelled"]
    if complete and len(cancelled) == 1 and D(cancelled[0]["lots"]) == remainder:
        return order["status"], dict(summary, cancelled_lots=format(remainder, "f"))
    return "unknown", dict(summary, unknown_lots=format(remainder, "f"))


def _fact(acct, cmd, position, openings, part, commands, stored):
    if not cmd:
        return ("unknown" if part.get("cmd") else "unsent"), {}
    if cmd.state in ACTIVE:
        return ("unknown" if cmd.state == "unknown" else "active"), {}
    if cmd.state != "succeeded":
        if cmd.state == "expired" and cmd.generation is not None:
            return "unknown", {}
        return ("rejected" if cmd.state == "rejected" else "unsent"), {}
    orig = _confirmed_order(cmd)
    requested = D(part["lots"])
    if (
        not orig
        or cmd.payload.get("action") != "open"
        or D(cmd.payload["lots"]) != requested
        or orig["status"] not in {"pending", "position"}
    ):
        return "unknown", {}
    snap = acct.snapshot
    ticket = orig["ticket"]
    live = [o for o in snap.get("orders", []) if o["ticket"] == ticket]
    history = [o for o in snap.get("history", []) if o["ticket"] == ticket]
    reliable = (
        snap.get("complete")
        and snap.get("broker_online")
        and not snap.get("errors")
        and not snap.get("reconcile_next_snapshot")
    )
    complete = reliable and snap.get("history_truncated") is False
    if len(live) > 1 or any(not matches(orig, o, command_id=cmd.id) for o in history):
        return "unknown", {"ticket": ticket}
    if position:
        if not matches(orig, position.anchor, command_id=cmd.id):
            return "unknown", {"ticket": ticket}
        filled = D(position.anchor["lots"])
        if position.status == "closed" and D(position.remaining_lots) == 0:
            if any(o["ticket"] in {ticket, position.ticket} for o in snap.get("orders", [])):
                return "unknown", {"ticket": ticket}
            closed = dict(position.anchor, ticket=position.ticket, status="closed")
            return _quantity(closed, requested, filled, history, complete=complete)
        current = [o for o in snap.get("orders", []) if same_order(position, o, openings)]
        if len(current) == 1 and (ticket == position.ticket or not live):
            return _quantity(current[0], requested, filled, history, complete=complete)
        if snap.get("reconcile_next_snapshot") and orig["status"] == "position" and not live:
            return _quantity(orig, requested, filled, history, complete=False)
        return "unknown", {"ticket": position.ticket}
    if live:
        order = live[0]
        if not matches(orig, order, command_id=cmd.id):
            return "unknown", {"ticket": ticket}
        if order["status"] == "pending":
            if (
                history
                or stored
                or D(order["lots"]) != requested
                or not _pending_matches(orig, order, part, commands)
            ):
                return "unknown", order
            return "pending", order
        if order["status"] == "position":
            return _quantity(order, requested, D(order["lots"]), history, complete=complete)
        return "unknown", order
    if snap.get("reconcile_next_snapshot") and not history:
        if orig["status"] == "position":
            return _quantity(orig, requested, D(orig["lots"]), [], complete=False)
        return "pending", orig
    # Only verified broker events may outlive the terminal's rolling history.
    if not history or not reliable:
        history = stored
    if not history or any(not matches(orig, o, command_id=cmd.id) for o in history):
        return "unknown", {"ticket": ticket}
    closed = [o for o in history if o["status"] == "closed"]
    if closed and all(o["order_type"] in {"buy", "sell"} for o in closed):
        filled = sum(D(o["lots"]) for o in closed)
        if (
            len({(o.get("open_time"), o["open_price"]) for o in closed}) != 1
            or len({o["broker_time"] for o in closed}) != len(closed)
            or (filled == requested and len(history) != len(closed))
        ):
            return "unknown", {"ticket": ticket}
        return _quantity(closed[0], requested, filled, history, complete=complete)
    if (
        len(history) == 1
        and history[0]["status"] == "cancelled"
        and D(history[0]["lots"]) == requested
    ):
        return "cancelled", history[0]
    return "unknown", {"ticket": ticket}


def state(db, plan, step_id):
    row = db.get(m.ConditionState, (plan.id, plan.approved_version, step_id))
    return row.evidence.get("touch") if row else None


def facts(db, acct, plan, data):
    from collections import Counter, defaultdict

    ids = {
        p[k] for p in data["parts"] for k in ("cmd", "modify", "prior_modify", "cancel") if p.get(k)
    }
    commands = {
        c.id: c
        for c in db.scalars(
            select(m.Command).where(
                m.Command.account_id == acct.id,
                m.Command.plan_id == plan.id,
                m.Command.version == plan.approved_version,
                m.Command.id.in_(ids),
            )
        )
    }
    positions = {
        p.origin_key: p
        for p in db.scalars(
            select(m.Position).where(
                m.Position.account_id == acct.id,
                m.Position.source_plan_id == plan.id,
                m.Position.origin_key.in_(ids),
            )
        )
    }
    openings = current_openings(db, acct, list(positions.values()))
    stored = defaultdict(list)
    missing = set(commands) - set(positions)
    if missing:
        for key, payload in db.execute(
            select(m.Event.command_id, m.Event.payload).where(
                m.Event.account_id == acct.id,
                m.Event.plan_id == plan.id,
                m.Event.command_id.in_(missing),
                m.Event.kind.in_(("broker_ticket_closed", "broker_order_cancelled")),
            )
        ):
            stored[key].append(payload["order"])
    claims = Counter(part["cmd"] for part in data["parts"] if part.get("cmd"))
    result = []
    for part in data["parts"]:
        key = part.get("cmd")
        cmd = commands.get(key)
        if key and claims[key] != 1:
            result.append(("unknown", {}, cmd))
            continue
        status, order = _fact(acct, cmd, positions.get(key), openings, part, commands, stored[key])
        if status == "cancelled" and part.get("replace"):
            cancel = commands.get(part.get("cancel"))
            receipt = _confirmed_order(cancel)
            if (
                receipt
                and cancel.payload.get("action") == "cancel"
                and cancel.payload.get("ticket") == order["ticket"]
                and receipt["status"] == "cancelled"
                and matches(_confirmed_order(cmd), receipt)
                and D(receipt["lots"]) == D(part["lots"])
            ):
                status = "unsent"
            else:
                status = "unknown"
        result.append((status, order, cmd))
    return result


def progress(db, acct, plan):
    if not plan.approved_version or plan.account_id != acct.id:
        return None
    revision = db.get(m.Revision, (plan.id, plan.approved_version))
    if not revision or not revision.spec.get("steps"):
        return None
    data = state(db, plan, revision.spec["steps"][0]["id"])
    if not data:
        return None
    totals = dict.fromkeys(
        (
            "planned",
            "filled",
            "pending",
            "unsent",
            "unknown",
            "position",
            "cancelled",
            "rejected",
            "active",
        ),
        D(0),
    )
    rows = []
    for i, (status, order, cmd) in enumerate(facts(db, acct, plan, data)):
        part = data["parts"][i]
        lots = D(part["lots"])
        totals["planned"] += lots
        filled = D(order.get("filled_lots", lots if status in {"position", "closed"} else 0))
        totals["filled"] += filled
        if status == "position" or order.get("position_lots"):
            totals["position"] += D(order.get("position_lots", order["lots"]))
        totals["cancelled"] += D(order.get("cancelled_lots", 0))
        if status not in {"position", "closed"}:
            totals[status] += D(order.get("unknown_lots", lots))
        item = dict(index=i + 1, lots=part["lots"], status=status, command_id=part.get("cmd"))
        if order:
            item.update(
                {
                    k: order[k]
                    for k in (
                        "sl",
                        "tp",
                        "ticket",
                        "filled_lots",
                        "position_lots",
                        "cancelled_lots",
                        "unknown_lots",
                    )
                    if k in order
                }
            )
            if order.get("open_price"):
                item["price"] = order["open_price"]
        if cmd and cmd.result and status in {"rejected", "unknown", "unsent"}:
            item["reason"] = cmd.result.get("reason") or cmd.result.get("code")
        rows.append(item)
    stamp = (
        acct.snapshot.get("captured_at")
        if acct.snapshot.get("complete")
        and acct.snapshot.get("broker_online")
        and not acct.snapshot.get("reconcile_next_snapshot")
        and not acct.snapshot.get("errors")
        and not any(row["status"] == "unknown" for row in rows)
        else data.get("last_confirmed_at")
    )
    return dict(
        parts=len(rows),
        orders=rows,
        triggered=bool(data.get("triggered") or totals["filled"]),
        verified_at=stamp,
        last_confirmed_at=stamp,
        **{k: format(v, "f") for k, v in totals.items()},
    )


def expand(db, plan, spec):
    """Project the signed logical rule onto its confirmed fills, never pending tickets."""
    from .domain import digest

    root = spec.steps[0].id
    data = state(db, plan, root)
    if not data or not data.get("triggered"):
        return spec
    ids = {p.get("cmd"): i for i, p in enumerate(data["parts"]) if p.get("cmd")}
    aliases = []
    for row in db.scalars(
        select(m.ConditionState).where(
            m.ConditionState.plan_id == plan.id, m.ConditionState.version == plan.approved_version
        )
    ):
        key = row.evidence.get("command_id")
        if (
            key in ids
            and row.evidence.get("position_id")
            and not row.evidence.get("transferred_to")
        ):
            aliases.append((ids[key], row.step_id, row.evidence["position_id"]))
    if not aliases:
        return spec
    members = sorted(aliases)
    spec = spec.model_copy(deep=True)
    from .watch_scope import project
    if len(members) == 1:
        return project(db, plan, spec, members)
    original = list(spec.steps)
    for step in original:
        if step.intent.position_step != root:
            continue
        if step.module == "exit":
            step.trigger = root
            step.targets = [name for _, name, _ in members]
            step.exit_scope = "selected_positions"
        if step.module != "protection":
            continue
        for _, alias, pid in members:
            if alias == root:
                continue
            spec.positions[alias] = pid
            child = step.model_copy(deep=True)
            child.id = "tg_" + digest([step.id, pid])[:32]
            child.rule_id = "tg_" + digest([step.rule_id, pid])[:32]
            child.intent.position_step = alias
            if child.after == root:
                child.after = alias
            elif child.after and any(
                s.id == child.after and s.module == "protection" for s in original
            ):
                child.after = "tg_" + digest([child.after, pid])[:32]
            spec.steps.append(child)
    return project(db, plan, spec, members)


def reserved(db, acct, exclude=None):
    """Additional account risk absent from the broker's live order snapshot."""
    total = D(0)
    query = (
        select(m.Plan, m.ConditionState)
        .join(m.ConditionState, m.Plan.id == m.ConditionState.plan_id)
        .where(
            m.Plan.account_id == acct.id,
            m.Plan.approved_version == m.ConditionState.version,
            m.Plan.state.in_(("active", "paused_entries")),
            m.Plan.id != exclude,
        )
    )
    for plan, row in db.execute(query):
        evidence = row.evidence or {}
        if evidence.get("opening") and evidence.get("command"):
            total += D((evidence.get("reservation") or {}).get("unsent_risk", 0))
        batch = evidence.get("touch")
        if not batch or not batch.get("worst_risk"):
            continue
        rows = facts(db, acct, plan, batch)
        stopped = (
            batch.get("withdrawn")
            or batch.get("breach")
            or batch.get("triggered")
            or batch.get("refused")
            or any(
                status in ("position", "closed") or order.get("filled_lots")
                for status, order, _ in rows
            )
        )
        live = {o["ticket"] for o in acct.snapshot["orders"]}
        for part, (status, order, cmd) in zip(batch["parts"], rows, strict=True):
            if status == "unknown" and order.get("unknown_lots"):
                risk = (
                    D(part["risk_usd"])
                    if part.get("risk_usd")
                    else D(batch["worst_risk"]) * D(part["lots"]) / D(batch["target"]["lots"])
                )
                total += risk * D(order["unknown_lots"]) / D(part["lots"])
            elif (status in ("active", "unknown") and order.get("ticket") not in live) or (
                not stopped
                and plan.state == "active"
                and (
                    status == "unsent" or (status == "rejected" and cmd and cmd.generation is None)
                )
            ):
                total += (
                    D(part["risk_usd"])
                    if part.get("risk_usd")
                    else D(batch["worst_risk"]) * D(part["lots"]) / D(batch["target"]["lots"])
                )
    return total


def unresolved_fill(db, acct):
    """A broker-confirmed partial execution is not evidence about the remaining lots."""
    query = (
        select(m.Plan, m.ConditionState)
        .join(m.ConditionState, m.Plan.id == m.ConditionState.plan_id)
        .where(
            m.Plan.account_id == acct.id,
            m.Plan.approved_version == m.ConditionState.version,
            m.Plan.state.in_(("active", "paused_entries", "stopped")),
            m.ConditionState.evidence["touch"].is_not(None),
        )
    )
    for plan, row in db.execute(query):
        batch = (row.evidence or {}).get("touch")
        if batch and any(
            status == "unknown" and o.get("unknown_lots")
            for status, o, _ in facts(db, acct, plan, batch)
        ):
            return True
    return False


def available_limit(db, acct, plan, payload, limit):
    from .supervision import adds_risk

    if not adds_risk(payload):
        return limit
    if unresolved_fill(db, acct):
        fail("RECONCILIATION_REQUIRED", "账户有部分成交余量待核实，暂停新增风险")
    return D(limit) - reserved(db, acct, plan.id)
