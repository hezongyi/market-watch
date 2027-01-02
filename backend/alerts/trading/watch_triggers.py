"""Read-only trigger projection from signed terms and verified current ownership."""

from collections import defaultdict

from sqlalchemy import select

from . import models as m
from . import positions, touch, watch_scope
from .plan_engine import protection_levels


def read(db, acct):
    pairs = db.execute(
        select(m.Position, m.Assignment)
        .join(
            m.Assignment,
            (m.Position.id == m.Assignment.position_id)
            & (m.Position.account_id == m.Assignment.account_id),
        )
        .where(
            m.Position.account_id == acct.id,
            m.Position.status == "open",
            m.Assignment.ended_at.is_(None),
        )
    ).all()
    openings = positions.current_openings(db, acct, (pos for pos, _ in pairs))
    owned = defaultdict(dict)
    waiting = False
    for pos, grant in pairs:
        matches = [
            o for o in acct.snapshot.get("orders", ()) if positions.same_order(pos, o, openings)
        ]
        if len(matches) == 1:
            owned[grant.plan_id, grant.version][pos.ticket] = (pos.id, pos.anchor)
        else:
            waiting = True
    levels = {}
    for plan in db.scalars(
        select(m.Plan).where(m.Plan.account_id == acct.id, m.Plan.approved_version.is_not(None))
    ):
        members = owned[plan.id, plan.approved_version]
        if not members and plan.state in {"completed", "expired", "released", "transferred"}:
            continue
        rev = db.get(m.Revision, (plan.id, plan.approved_version))
        scope = watch_scope.current(db, plan)
        progress = touch.progress(db, acct, plan)
        if progress:
            for part in progress["orders"]:
                if part["status"] == "pending":
                    ticket = part["ticket"]
                    order = next(o for o in acct.snapshot["orders"] if o["ticket"] == ticket)
                    members[ticket] = (None, order)
                elif part["status"] in {"unknown", "active", "unsent", "rejected"}:
                    waiting = True
        waiting |= not members or plan.state != "active"
        for ticket, (pid, anchor) in members.items():
            levels[ticket] = tuple(
                protection_levels(rev.spec, scope.spec if scope else None, pid, anchor)
            )
    return levels, waiting
