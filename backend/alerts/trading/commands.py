"""Register an approved action while holding the account lock."""
from decimal import Decimal

from sqlalchemy import String, cast, literal, select

from ..storage import Preference, uid
from . import models as m
from .domain import ACTIVE, check_intent, digest, fail, order_hash
from .exits import check_exit_sizes
from .supervision import adds_risk, require_runtime


def blocking(db, account_id, *, include_waiting_entries=True):
    query = select(m.Command.id).where(m.Command.account_id == account_id, m.Command.state.in_(ACTIVE))
    if not include_waiting_entries:
        # A definitely unsent deferred entry can wait without monopolizing
        # the account. A command already dispatched always blocks new work.
        key = literal("entry-preparation:") + m.Command.plan_id + ":" + cast(m.Command.version, String)
        prepared = select(Preference.key).where(Preference.key == key).exists()
        opening = m.Command.payload["action"].as_string() == "open"
        amendment = ((m.Command.payload["action"].as_string() == "modify")
                     & m.Command.payload["price"].as_string().is_not(None))
        scale = select(m.RuleRun.id).where(
            m.RuleRun.account_id == m.Command.account_id, m.RuleRun.command_id == m.Command.id,
            m.RuleRun.evidence["scale"]["parent"].as_string().is_not(None),
        ).exists()
        # A frozen candle guard that failed *local* distance preflight has
        # never reached the bridge. Let independent exposure reductions run.
        guard = m.Command.result["waiting_guard"].as_string().is_not(None)
        waiting = ((opening & prepared) | ((opening | amendment) & scale) | guard)
        query = query.where(~((m.Command.state == "accepted") & m.Command.generation.is_(None) & waiting))
    return db.scalar(query.order_by((m.Command.state == "unknown").desc()).limit(1))


def upgrade_target(db, acct, plan, payload):
    """Only upgrade legacy authorizations with independent pre-approval evidence."""
    from sqlalchemy import select

    from .archive import stamp

    if not payload.get("ticket"):
        return payload
    order = next((o for o in acct.snapshot["orders"] if o["ticket"]==payload["ticket"]),None)
    if not order or payload.get("expected_order_hash") != order_hash(order,legacy=True):
        return payload
    rev = db.get(m.Revision,(plan.id,plan.approved_version))
    opened = stamp(order.get("open_time") or order["broker_time"])
    candidates = set()
    for ev in db.scalars(select(m.ArchiveEvidence).join(m.ArchiveOrder).where(
            m.ArchiveOrder.account_id==acct.id, m.ArchiveOrder.ticket==order["ticket"],
            m.ArchiveOrder.kind==order["status"], m.ArchiveEvidence.source=="bridge")):
        if not ev.locator.isdigit() or int(ev.locator)>rev.created_at:
            continue
        facts=ev.facts
        if (facts.get("symbol")==order["symbol"] and facts.get("side")==order["order_type"]
                and all(facts.get(k) is not None and Decimal(facts[k])==Decimal(order[k])
                        for k in ("lots","open_price","sl","tp"))):
            candidates.add(facts.get("opened"))
    if not opened or candidates!={opened}:
        fail("TICKET_CONFLICT","旧版授权缺少唯一开仓凭证，请从订单详情重新审阅操作")
    return {**payload,"expected_order_hash":order_hash(order),
            "expected_identity":digest([order["ticket"],order["order_type"],order.get("open_time") or order["broker_time"]])}


def check_risk(db, acct, plan, payload, at, account_limit):
    """Recompute reservations on both registration and dispatch."""
    from .touch import available_limit

    limit = available_limit(db, acct, plan, payload, account_limit)
    check_intent(acct, payload, at, risk_limit=limit)


def register(db, acct, plan, spec, step, payload, *, at, request_id, command_step, intent_hash, deadline, evidence, wait_before_send=False):
    from .events import event

    if step.exit_window_seconds and at >= deadline:
        fail("EXIT_WINDOW_MISSED","平仓派发期限已过")
    if not plan.approved_version or plan.account_id != acct.id:
        fail("NOT_APPROVED", "Command requires an approved version on this account")
    if step.module == "entry" and payload["action"]=="open" and spec.group_budget_usd:
        payload = {**payload, "max_loss_usd":str(min(Decimal(payload["max_loss_usd"]), Decimal(spec.group_budget_usd)))}
    if spec.schema_version==1 and payload.get("ticket") and not step.intent.ticket:
        from .positions import require_unclaimed
        require_unclaimed(db,acct,payload["ticket"],plan.id)
    payload = upgrade_target(db,acct,plan,payload)
    check_risk(db, acct, plan, payload, at, spec.max_account_risk_usd)
    if spec.schema_version == 2 and step.module == "entry":
        from .initial import check_entry_risk
        check_entry_risk(acct, spec, step, payload, at)
    if payload["action"] != "open":
        target = next(o for o in acct.snapshot["orders"] if o["ticket"] == payload["ticket"])
        payload = {**payload, "expected_identity": digest([target["ticket"], target["order_type"],
                   target.get("open_time") or target["broker_time"]])}
        if payload["action"] == "close" and spec.schema_version == 2 and Decimal(payload["lots"]) < Decimal(target["lots"]):
            evidence = {**evidence, "expected_remainder": {
                "lots": str(Decimal(target["lots"]) - Decimal(payload["lots"])),
                **{k: target[k] for k in ("sl", "tp", "open_price", "symbol", "order_type")},
            }}
        if payload["action"] == "modify" and spec.schema_version == 2:
            evidence = {**evidence, "expected_modification": {
                "ticket": target["ticket"], "status": target["status"], "lots": target["lots"],
                "open_price": payload.get("price", target["open_price"]),
                "sl": payload.get("sl", target["sl"]), "tp": payload.get("tp", target["tp"]),
            }}
    if adds_risk(payload):
        if plan.state == "paused_entries":
            fail("ENTRIES_PAUSED", "New entries are paused")
        require_runtime(db, spec.model_dump(), acct.id)
    if payload["action"] == "open":
        rule = next(r for r in acct.snapshot["instruments"] if r["symbol"] == step.intent.symbol)
        if not evidence.get("touch_part"):
            check_exit_sizes(spec, step.id, Decimal(payload["lots"]), rule)
    cmd = m.Command(id=uid(), account_id=acct.id, request_id=request_id,
                    plan_id=plan.id, version=plan.approved_version, step_id=command_step,
                    intent_hash=intent_hash, payload=payload, state="accepted",
                    expires_at=deadline if wait_before_send else min(deadline, at + 30000), updated_at=at)
    run = None
    if spec.schema_version == 2:
        from .coordination import candidate_tier
        from .revisions import bind_run
        run = bind_run(db, acct, plan, step, cmd, {
            **evidence, "coordination": {"group": bool(step.targets), "flatten": candidate_tier(step) in (0.5,1), "add": step.module == "add"}
        })
    db.add(cmd)
    db.flush()
    if run:
        db.add(run)
        db.flush()
    accepted = {"state": "accepted", **evidence}
    accepted.update(stop_record(evidence, payload, step.intent.max_loss_usd))
    event(db, acct, "command_accepted", accepted,
          plan_id=plan.id, command_id=cmd.id)
    return cmd


def stop_record(evidence, payload, limit):
    scale = evidence.get("scale") or {}
    trigger = evidence.get("trigger_evidence") or evidence
    root = trigger.get("initial_stop") or scale.get("stop_evidence")
    if payload["action"] in {"open", "modify"} and isinstance(root, dict) and root.get("sl"):
        budget = trigger.get("budget") or {}
        return {"stop_calculation": {
            **{key: root[key] for key in ("start", "end", "high", "low", "atr", "atr_end",
                "shift", "timeframe", "revision_id", "as_of", "sl") if key in root},
            "lots": payload.get("lots") or budget.get("lots") or scale.get("lots"),
            "risk": budget.get("worst_risk") or scale.get("risk"),
            "limit": payload.get("max_loss_usd") or limit,
        }}
    return {}


def once_guard(db, cmd):
    if cmd.generation is not None or not cmd.step_id.startswith("trail_") or cmd.payload["action"] != "modify":
        return None
    proof = db.scalar(select(m.RuleRun.evidence).where(m.RuleRun.command_id == cmd.id,
                                                       m.RuleRun.account_id == cmd.account_id))
    if proof and proof.get("once_at") and proof.get("occurrence") == cmd.intent_hash:
        return proof
    return None


def expire_queued(db, acct, cmd, at):
    cmd.state, cmd.updated_at = "expired", at
    if proof := once_guard(db, cmd):
        from .protection import mark_missed

        mark_missed(db, acct, cmd.plan_id, cmd.version, proof["parent_step"], proof, command_id=cmd.id)


def expire_commands(db, acct, at):
    from .events import event

    for cmd in db.scalars(select(m.Command).where(m.Command.account_id == acct.id,
                               m.Command.state.in_(ACTIVE - {"unknown"}), m.Command.expires_at <= at)):
        if cmd.state == "accepted":
            expire_queued(db, acct, cmd, at)
        else:
            cmd.state, cmd.updated_at = "unknown", at
        event(db, acct, "command_" + cmd.state, {"reason": "deadline"}, command_id=cmd.id, plan_id=cmd.plan_id)
