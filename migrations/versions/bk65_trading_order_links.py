"""Persist explicit OMS plan to broker order references."""
from alembic import op
from alerts.trading import models as m
from alerts.trading.models import PlanOrderReference
from alerts.trading.order_links import record_event, record_reference
from sqlalchemy import select
from sqlalchemy.orm import Session

revision = "bk65_trading_order_links"
down_revision = "bj63_order_archive"
branch_labels = depends_on = None


def upgrade():
    bind = op.get_bind()
    PlanOrderReference.__table__.create(bind, checkfirst=True)
    with Session(bind, join_transaction_mode="create_savepoint") as db:
        succeeded_commands = set()
        for event in db.scalars(select(m.Event).where(m.Event.plan_id.is_not(None))):
            account = db.get(m.Account, event.account_id)
            if account:
                record_event(db, account, event_id=event.id, kind=event.kind,
                             payload=event.payload or {}, plan_id=event.plan_id,
                             command_id=event.command_id)
                if event.kind == "command_succeeded" and event.command_id:
                    succeeded_commands.add(event.command_id)
        for command in db.scalars(select(m.Command).where(m.Command.state == "succeeded")):
            account = db.get(m.Account, command.account_id)
            if account and command.result and command.id not in succeeded_commands:
                record_event(db, account, event_id=f"command:{command.id}:succeeded",
                             kind="command_succeeded", payload={"result": command.result},
                             plan_id=command.plan_id, command_id=command.id)
        for plan in db.scalars(select(m.Plan)):
            revision = db.get(m.Revision, (plan.id, plan.approved_version or plan.version))
            attached = revision and (revision.spec or {}).get("attached")
            if not attached:
                continue
            account = db.get(m.Account, plan.account_id)
            if not account:
                continue
            ticket, symbol = str(attached.get("ticket", "")), attached.get("symbol")
            rows = list(db.scalars(select(m.ArchiveOrder).where(
                m.ArchiveOrder.account_id == account.id, m.ArchiveOrder.ticket == ticket,
                m.ArchiveOrder.symbol == symbol, m.ArchiveOrder.opened.is_not(None))))
            openings = {row.opened for row in rows}
            if len(openings) == 1:
                row = rows[0]
                record_reference(db, account, plan.id, "holding", {
                    "ticket": row.ticket, "symbol": row.symbol, "opened": row.opened,
                    "order_type": row.facts.get("side"),
                }, relation="managed_by_plan", evidence_kind="plan_attachment",
                    evidence_id=f"approval:{plan.id}:{plan.approved_version or plan.version}")
        db.commit()


def downgrade():
    raise RuntimeError("Retain plan-to-order provenance during application rollback.")
