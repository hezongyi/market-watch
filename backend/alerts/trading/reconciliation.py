"""Reconcile each plan against positively identified tickets and verified receipts."""

from collections import defaultdict
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from ..capabilities.context import CapabilityError
from . import models as m
from .domain import ACTIVE, digest
from .money import usd_tick_value


def pending_fill_matches(order, command_id):
    # MT4 carries the command UUID prefix through a pending order's activation.
    # Ticket, side, size and protection alone cannot prove a reused ticket.
    return bool(command_id and order.get("comment") == "MW:" + command_id[:20])


def matches(original, order, *, command_id=None):
    if original["symbol"] != order["symbol"] or original["ticket"] != order["ticket"]:
        return False
    if original["status"] == "pending":
        if order["status"] in {"position", "closed"}:
            return (order["order_type"] in {original["order_type"], original["order_type"].split("_")[0]}
                    and pending_fill_matches(order, command_id))
        return order["order_type"] == original["order_type"] and same_opening(original, order)
    return (original["order_type"] == order["order_type"] and same_opening(original, order)
            and Decimal(original["open_price"]) == Decimal(order["open_price"]))


def same_opening(original, order):
    # Historical broker_time describes the close. An explicit historical
    # open_time can be compared with the opening receipt's older representation.
    opened = order.get("open_time") or (order["broker_time"] if order["status"] in {"pending", "position"} else None)
    return opened is not None and opened == (original.get("open_time") or original["broker_time"])


def history_key(order):
    return (order["ticket"], order["status"], order["broker_time"], Decimal(order["lots"]).normalize().to_eng_string(),
            order.get("close_price"))


def inventory(commands, snapshot):
    origins, protection, receipt_quantity, transferred = {}, {}, defaultdict(Decimal), defaultdict(Decimal)
    for cmd in sorted(commands, key=lambda c: (c.updated_at, c.id)):
        if cmd.state != "succeeded":
            continue
        result = cmd.result or {}
        order = result.get("order") or {}
        remainder = result.get("remaining_order")
        if order.get("status") in {"position", "pending"}:
            ticket = order["ticket"]
            protection[ticket] = order
            if cmd.payload["action"] == "open" or ticket not in origins:
                origins[ticket] = (order, cmd)
        if remainder and result.get("closed_lots"):
            receipt_quantity[cmd.payload["ticket"]] += Decimal(result["closed_lots"])
        elif cmd.payload["action"] in {"close", "cancel"} and order.get("status") in {"closed", "cancelled"}:
            receipt_quantity[order["ticket"]] += Decimal(order["lots"])
        if remainder:
            ticket = remainder["ticket"]
            protection[ticket] = remainder
            origins.setdefault(ticket, (remainder, cmd))
            if ticket != cmd.payload["ticket"]:
                transferred[cmd.payload["ticket"]] += Decimal(remainder["lots"])
    live = {o["ticket"]: o for o in snapshot.get("orders", []) if o["ticket"] in origins}
    history = defaultdict(dict)
    for order in snapshot.get("history", []):
        ticket = order["ticket"]
        if ticket in origins and order["status"] in {"closed", "cancelled"} and matches(
                origins[ticket][0], order, command_id=origins[ticket][1].id):
            history[ticket][history_key(order)] = order
    gaps, changed = {}, {}
    for ticket, (original, command) in origins.items():
        order = live.get(ticket)
        current = Decimal(order["lots"]) if order and matches(original, order, command_id=command.id) else Decimal(0)
        historical = sum(Decimal(o["lots"]) for o in history[ticket].values())
        covered = current + transferred[ticket] + max(receipt_quantity[ticket], historical)
        if covered != Decimal(original["lots"]) or (order and not matches(original, order, command_id=command.id)):
            gaps[ticket] = str(Decimal(original["lots"]) - covered)
        if order and (Decimal(order["sl"]) <= 0 or
                      any(Decimal(order[k]) != Decimal(protection[ticket][k]) for k in ("sl", "tp"))):
            changed[ticket] = {k: protection[ticket][k] for k in ("sl", "tp")}
    return origins, live, history, gaps, changed


def broker_review(acct, commands):
    snap = acct.snapshot
    _, live, history, gaps, changed = inventory(commands, snap)
    if "protection_conflicts" in snap:
        changed = {t: v for t, v in snap["protection_conflicts"].items() if t in live}
    return {"observed_at": acct.observed_at, "complete": snap.get("complete", False),
            "history_truncated": snap.get("history_truncated", True), "history_from": snap.get("history_from"),
            "orders": list(live.values()), "history": [o for rows in history.values() for o in rows.values()],
            "unmatched_tickets": sorted(gaps), "quantity_difference": gaps, "protection_conflicts": changed,
            "unresolved_commands": [c.id for c in commands if c.state in ACTIVE]}


def split_exposure_tickets(commands, snapshot):
    origins, live, _, gaps, _ = inventory(commands, snapshot)
    if any(ticket in gaps or not matches(origins[ticket][0], row, command_id=origins[ticket][1].id)
           for ticket, row in live.items()):
        from .domain import fail

        fail("GROUP_RISK_UNKNOWN", "拆票组内持仓身份或数量待核对")
    return live.keys()


def snapshot_exposure(snapshot, account_id=None, *, price_risks=None):
    account = SimpleNamespace(id=account_id, snapshot=snapshot, identity=snapshot["identity"])
    rules = {r["symbol"]: r for r in snapshot["instruments"]}
    exposure, unavailable = {}, {}
    for order in snapshot["orders"]:
        ticket = order["ticket"]
        rule = rules.get(order["symbol"]) or order.get("valuation")
        if (not rule or Decimal(rule["tick_size"]) <= 0 or Decimal(rule["tick_value"]) <= 0
                or Decimal(order["sl"]) <= 0):
            unavailable[ticket] = "contract_unavailable"
            continue
        try:
            from .money import reserved_fee
            value = usd_tick_value(account, rule, snapshot["captured_at"])
            fee = reserved_fee(account,order,snapshot["captured_at"])
        except CapabilityError as error:
            unavailable[ticket] = "fill_fx_unavailable" if error.code.startswith("FX_") else "contract_unavailable"
            continue
        distance = (Decimal(order["open_price"]) - Decimal(order["sl"])) * (
            1 if order["order_type"].startswith("buy") else -1)
        price_risk = max(Decimal(0), distance) * Decimal(order["lots"]) * value / Decimal(rule["tick_size"])
        exposure[ticket] = fee + price_risk
        if price_risks is not None:
            price_risks[ticket] = price_risk
    return exposure, unavailable


def carry_fees(acct, snapshot, commands, rates):
    """Keep the verified source rate through history rollover and ticket replacement."""
    from .opening_policy import commission_rate

    prior = {o["ticket"]: o for o in acct.snapshot.get("orders", [])}
    old_rates = acct.snapshot.get("opening_fee_rates", {})
    current = {o["ticket"]: o for o in snapshot["orders"]}
    observed = SimpleNamespace(snapshot=snapshot)
    observed_rates = {}
    for cmd in sorted(commands, key=lambda c: (c.updated_at, c.id)):
        result = cmd.result or {}
        remaining = result.get("remaining_order")
        if (
            cmd.payload.get("action") != "close"
            or not remaining
            or not result.get("broker_verified")
            or not result.get("closed_lots")
        ):
            continue
        before = cmd.payload["ticket"]
        after = remaining["ticket"]
        if before == after or after not in current or not matches(remaining, current[after]):
            continue
        source = prior.get(before)
        if (
            source
            and source["status"] == "position"
            and source["symbol"] == remaining["symbol"]
            and source["order_type"] == remaining["order_type"]
            and Decimal(source["open_price"]) == Decimal(remaining["open_price"])
            and Decimal(source["lots"])
            == Decimal(remaining["lots"]) + Decimal(result["closed_lots"])
            and before in old_rates
        ):
            rates[after] = old_rates[before]
    for ticket, order in current.items():
        old = prior.get(ticket)
        if old and ticket in old_rates and matches(old, order):
            rates[ticket] = str(max(Decimal(rates.get(ticket, 0)), Decimal(old_rates[ticket])))
        if ticket in rates:
            symbol = order["symbol"]
            if symbol not in observed_rates:
                observed_rates[symbol] = commission_rate(observed, symbol)
            rates[ticket] = str(max(Decimal(rates[ticket]), observed_rates[symbol]))
    return rates


def record_snapshot(db, acct, snapshot, *, check_protection=True):
    from .service import event

    if not snapshot["complete"] or snapshot["errors"] or not snapshot["broker_online"]:
        return
    groups = defaultdict(list)
    for cmd in db.scalars(select(m.Command).join(m.Plan, m.Command.plan_id == m.Plan.id).where(
            m.Command.account_id == acct.id, m.Plan.state != "archived", m.Command.state == "succeeded")):
        groups[cmd.plan_id].append(cmd)
    # A modify may be explicitly approved in a separate ticket-based plan.
    from .order_target import entry_cost, logical_entry
    all_commands = [c for commands in groups.values() for c in commands]
    if check_protection:
        # Compute once for all open tickets so account exposure is independent of group iteration order.
        rates={}
        active_tickets={o["ticket"]:o for o in snapshot["orders"]}
        for cmd in all_commands:
            ticket=((cmd.result or {}).get("order") or {}).get("ticket")
            if cmd.payload["action"]!="open" or ticket not in active_tickets:
                continue
            if not matches(cmd.result["order"],active_tickets[ticket],command_id=cmd.id):
                continue
            origin=db.get(m.Revision,(cmd.plan_id,cmd.version))
            costs=entry_cost(db,acct,origin,cmd)
            if costs and "fee_per_lot" in costs:
                previous = next((o for o in acct.snapshot.get("orders", [])
                    if o["ticket"] == ticket and matches(cmd.result["order"],o,command_id=cmd.id)),None)
                prior = acct.snapshot.get("opening_fee_rates", {}).get(ticket,0) if previous else 0
                rates[ticket]=str(max(Decimal(costs["fee_per_lot"]), Decimal(prior)))
        snapshot["opening_fee_rates"]=carry_fees(acct,snapshot,all_commands,rates)
    protection, pending_modifies, latest = {}, defaultdict(list), {}
    for cmd in sorted(all_commands, key=lambda c: (c.updated_at, c.id)):
        result = cmd.result or {}
        order = result.get("remaining_order") or result.get("order") or {}
        if order.get("status") in {"position", "pending"}:
            protection[order["ticket"]] = order
            latest[order["ticket"]] = cmd
        if order.get("status") == "pending" and cmd.payload["action"] == "modify":
            pending_modifies[order["ticket"]].append((order, cmd))
    in_flight = {
        payload.get("ticket") for payload in db.scalars(select(m.Command.payload).where(
            m.Command.account_id == acct.id, m.Command.state.in_(ACTIVE)))}
    if check_protection:
        _confirm_late_guards(db, acct, snapshot, latest, in_flight)
    conflicts = {}
    exposure = None
    prior_conflicts = acct.snapshot.get("protection_conflicts", {})
    for plan_id, commands in groups.items():
        origins, live, history, gaps, _ = inventory(commands, snapshot)
        if check_protection:
            for ticket, live_order in live.items():
                expected = {k: protection[ticket][k] for k in ("sl", "tp")}
                original, opening = origins[ticket]
                risk = None
                if opening.payload["action"] == "open" and original["status"] == "pending" and live_order["status"] == "position":
                    if not matches(original, live_order, command_id=opening.id):
                        risk = "fill_identity_unverified"
                    else:
                        budget = next((cmd for order, cmd in reversed(pending_modifies[ticket])
                                       if matches(original, order)), opening)
                        if exposure is None:
                            price_risks = {}
                            amounts, unavailable = snapshot_exposure(snapshot, acct.id, price_risks=price_risks)
                            exposure = sum(amounts.values(), Decimal(0))
                        risk = unavailable.get(ticket)
                        opening_revision = db.get(m.Revision, (opening.plan_id, opening.version))
                        # Match the original receipt's step budget. Account and group
                        # ceilings always use the full exposure, including paid fees.
                        step_amounts = amounts
                        if (opening_revision and opening_revision.spec.get("steps")
                                and not opening.payload.get("gtc")
                                and ticket not in snapshot["opening_fee_rates"]
                                and entry_cost(db, acct, opening_revision, opening) is None):
                            step_amounts = price_risks
                        if risk is None and step_amounts[ticket] > Decimal(budget.payload["max_loss_usd"]):
                            risk = "fill_exceeds_step_budget"
                        if not risk and (opening_revision.spec.get("opening_policy_v3") or opening_revision.spec.get("opening_policy_v2")) and logical_entry(db,opening_revision,opening):
                            from .opening_execution import fill_violation
                            risk = fill_violation((opening_revision.spec.get("opening_policy_v3") or opening_revision.spec.get("opening_policy_v2")), opening.payload, live_order["open_price"])
                        group_budget = opening_revision.spec.get("group_budget_usd")
                        if risk is None and group_budget:
                            group_risk = amounts[ticket]
                            if any((s.get("condition") or {}).get("scale") for s in opening_revision.spec["steps"]):
                                run=db.scalar(select(m.RuleRun).where(m.RuleRun.account_id==acct.id,
                                    m.RuleRun.command_id==opening.id))
                                if run and run.evidence.get("scale"):
                                    members=set(db.scalars(select(m.Position.ticket).where(
                                        m.Position.account_id==acct.id,m.Position.group_id==run.target_id,
                                        m.Position.status!="closed"))) | {ticket}
                                    if any(member not in amounts or member in unavailable for member in members):
                                        risk="fill_group_risk_unknown"
                                    else:
                                        group_risk=sum((amounts[k] for k in members), Decimal(0))
                            if opening_revision.spec.get("split_entry") or opening.payload.get("gtc"):
                                try:
                                    members = split_exposure_tickets(commands, snapshot)
                                    if any(member in unavailable for member in members):
                                        risk = "fill_group_risk_unknown"
                                    else:
                                        group_risk = sum((amounts[member] for member in members), Decimal(0))
                                except CapabilityError:
                                    risk = "fill_group_risk_unknown"
                            if risk is None and group_risk > Decimal(group_budget):
                                risk = "fill_exceeds_group_budget"
                        # Aggregate risk is checked at the fill and while an aggregate conflict is open.
                        # Later independent plans retain their own account ceiling.
                        prior = prior_conflicts.get(ticket, {}).get("reason")
                        if risk is None and (prior or not db.scalar(select(m.Event.id).where(
                                m.Event.account_id == acct.id, m.Event.source_key == "fill:" + opening.id))):
                            revision = opening_revision if budget.id == opening.id else db.get(m.Revision, (budget.plan_id, budget.version))
                            if unavailable:
                                risk = "fill_fx_unavailable" if "fill_fx_unavailable" in unavailable.values() else "fill_account_risk_unknown"
                            elif exposure > Decimal(revision.spec["max_account_risk_usd"]):
                                risk = "fill_exceeds_account_budget"
                if not risk and (ticket in in_flight or (Decimal(live_order["sl"]) > 0 and all(
                        Decimal(live_order[k]) == Decimal(v) for k, v in expected.items()))):
                    continue
                if not risk and conflicts.get(ticket, {}).get("reason"):
                    continue
                if risk:
                    expected["reason"] = risk
                conflicts[ticket] = expected
                if prior_conflicts.get(ticket) != expected:
                    event(db, acct, "protection_changed", {"order": live[ticket], "expected": expected}, plan_id=plan_id)
        for ticket, (original, cmd) in origins.items():
            rows = sorted(history[ticket].values(), key=lambda o: o["broker_time"])
            fill = live.get(ticket) or next((o for o in rows if o["status"] == "closed"), None)
            if cmd.payload["action"] == "open" and original["status"] == "pending" and fill and fill["order_type"] in {"buy", "sell"} and matches(
                    original, fill, command_id=cmd.id):
                from .positions import fill as record_fill
                if fill["status"] == "position":
                    record_fill(db, cmd, fill, snapshot=snapshot)
                event(db, acct, "broker_entry_filled", {"order": fill}, key="fill:" + cmd.id,
                      plan_id=plan_id, command_id=cmd.id)
            for index, order in enumerate(rows):
                if order["status"] == "cancelled":
                    kind = "broker_order_cancelled"
                elif (ticket not in live and ticket not in gaps and index == len(rows) - 1 and
                      not any((c.result or {}).get("remaining_ticket") not in (None, ticket)
                              and c.payload.get("ticket") == ticket for c in commands)):
                    kind = "broker_ticket_closed"
                elif ticket in gaps and ticket not in live:
                    # Incomplete history cannot establish whether this was the last exit.
                    kind = "broker_exit_observed"
                else:
                    kind = "broker_partial_exit"
                event(db, acct, kind, {"order": order, "history_truncated": snapshot["history_truncated"]},
                      key=kind + ":" + digest(history_key(order)), plan_id=plan_id, command_id=cmd.id)
    if check_protection:
        snapshot["protection_conflicts"] = conflicts


def _confirm_late_guards(db, acct, snap, latest, in_flight):
    """An early snapshot can still show the old SL after a successful receipt."""
    from .domain import order_hash
    from .revisions import owner

    for current in snap["orders"]:
        ticket = current["ticket"]
        cmd = latest.get(ticket)
        if (ticket in in_flight or current["status"] != "position" or not cmd
                or cmd.payload["action"] != "modify" or not cmd.step_id.startswith("trail_")
                or snap["captured_at"] <= cmd.updated_at or cmd.result.get("snapshot_confirmed_at")
                or not cmd.result.get("order") or order_hash(current) != order_hash(cmd.result["order"])):
            continue
        run = db.scalar(select(m.RuleRun).where(m.RuleRun.command_id == cmd.id, m.RuleRun.account_id == acct.id))
        if not run or not run.evidence.get("once_at") or run.evidence.get("occurrence") != cmd.intent_hash:
            continue
        grant = owner(db, acct, run.position_id)
        pos = db.get(m.Position, run.position_id)
        if (grant and grant.plan_id == cmd.plan_id and grant.version == cmd.version
                and grant.generation == run.generation and pos and pos.ticket == ticket):
            cmd.result = {**cmd.result, "snapshot_confirmed_at": snap["captured_at"]}
