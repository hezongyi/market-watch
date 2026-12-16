"""Register an approved action while holding the account lock."""
from decimal import Decimal

from ..storage import uid
from . import models as m
from .domain import check_intent, digest, fail, order_hash
from .exits import check_exit_sizes
from .supervision import adds_risk, require_runtime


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


def register(db, acct, plan, spec, step, payload, *, at, request_id, command_step, intent_hash, deadline, evidence):
    from .service import event

    if not plan.approved_version or plan.account_id != acct.id:
        fail("NOT_APPROVED", "Command requires an approved version on this account")
    if step.module == "entry" and payload["action"]=="open" and spec.group_budget_usd:
        payload = {**payload, "max_loss_usd":str(min(Decimal(payload["max_loss_usd"]), Decimal(spec.group_budget_usd)))}
    if spec.schema_version==1 and payload.get("ticket") and not step.intent.ticket:
        from .positions import require_unclaimed
        require_unclaimed(db,acct,payload["ticket"],plan.id)
    payload = upgrade_target(db,acct,plan,payload)
    check_intent(acct, payload, at, risk_limit=spec.max_account_risk_usd)
    if spec.schema_version == 2 and step.module == "entry":
        from .initial import check_entry_risk
        check_entry_risk(acct, spec, step, payload, at)
    if payload["action"] != "open":
        target = next(o for o in acct.snapshot["orders"] if o["ticket"] == payload["ticket"])
        payload = {**payload, "expected_identity": digest([target["ticket"], target["order_type"],
                   target.get("open_time") or target["broker_time"]])}
    if adds_risk(payload):
        if plan.state == "paused_entries":
            fail("ENTRIES_PAUSED", "New entries are paused")
        require_runtime(db, spec.model_dump(), acct.id)
    if payload["action"] == "open":
        rule = next(r for r in acct.snapshot["instruments"] if r["symbol"] == step.intent.symbol)
        check_exit_sizes(spec, step.id, Decimal(payload["lots"]), rule)
    cmd = m.Command(id=uid(), account_id=acct.id, request_id=request_id,
                    plan_id=plan.id, version=plan.approved_version, step_id=command_step,
                    intent_hash=intent_hash, payload=payload, state="accepted",
                    expires_at=min(deadline, at + 30000), updated_at=at)
    run = None
    if spec.schema_version == 2:
        from .revisions import bind_run
        run = bind_run(db, acct, plan, step, cmd, evidence)
    db.add(cmd)
    db.flush()
    if run:
        db.add(run)
        db.flush()
    event(db, acct, "command_accepted", {"state": "accepted", **evidence},
          plan_id=plan.id, command_id=cmd.id)
    return cmd
