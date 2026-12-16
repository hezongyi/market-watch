"""Audit one account. Optionally restore proven historical links, never execution authority."""

import argparse
import json
from collections import defaultdict

from alerts.storage import transaction
from alerts.trading import models as m
from alerts.trading.domain import ACTIVE
from alerts.trading.order_links import _opened, record_reference
from sqlalchemy import func, select


def audit(db, account_id, *, after=None, limit=100, apply=False):
    if not 1 <= limit <= 500:
        raise ValueError("limit must be 1..500")
    account = select(m.Account).where(m.Account.id == account_id)
    acct = db.scalars(account.with_for_update() if apply else account).one()
    result = dict(
        plans=db.scalar(select(func.count(m.Plan.id)).where(m.Plan.account_id == acct.id)),
        holdings=sum(o.get("status") == "position" for o in acct.snapshot.get("orders", [])),
        pending=db.scalar(select(func.count(m.Command.id)).where(
            m.Command.account_id == acct.id, m.Command.state.in_(ACTIVE))),
        candidates=[], incomplete=[], ambiguous=[], inserted=0, next=None,
    )
    owners = defaultdict(set)
    origins = defaultdict(set)
    for ref in db.scalars(select(m.PlanOrderReference).where(m.PlanOrderReference.account_id == acct.id)):
        if ref.opened:
            owners[ref.ticket, ref.symbol, ref.opened].add(ref.plan_id)
            if ref.relation == "opened_by_plan":
                origins[ref.ticket, ref.symbol, ref.opened].add(ref.plan_id)
    # Look beyond page boundaries before declaring any opening identity unique.
    matching = defaultdict(set)
    page = []
    query = select(m.Command).where(m.Command.account_id == acct.id,
                                    m.Command.state == "succeeded").order_by(m.Command.id)
    for cmd in db.scalars(query.execution_options(yield_per=200)):
        if cmd.payload.get("action") != "open" or cmd.payload.get("order_type") not in (None, "buy", "sell"):
            continue
        order = (cmd.result or {}).get("order") or {}
        key = (str(order.get("ticket") or ""), order.get("symbol"), _opened(order))
        matching[key].add(cmd.id)
        if (not after or cmd.id > after) and len(page) <= limit:
            page.append((cmd, order, key))
    if len(page) > limit:
        result["next"] = page[limit-1][0].id
    for cmd, order, key in page[:limit]:
        if (not all(key) or order.get("status") != "position" or key[1] != cmd.payload.get("symbol")
                or order.get("order_type") not in {"buy", "sell"}
                or cmd.payload.get("order_type", order["order_type"]) != order["order_type"]):
            result["incomplete"].append(cmd.id)
        elif origins[key] == {cmd.plan_id} and len(matching[key]) == 1:
            continue
        elif len(matching[key]) != 1 or owners[key] - {cmd.plan_id}:
            result["ambiguous"].append(cmd.id)
        elif not owners[key]:
            result["candidates"].append(cmd.id)
            if apply:
                ref = record_reference(db, acct, cmd.plan_id, cmd.step_id, order,
                    relation="opened_by_plan", evidence_kind="command_succeeded",
                    evidence_id=f"command:{cmd.id}:succeeded")
                result["inserted"] += int(ref is not None)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account-id", required=True)
    parser.add_argument("--after")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with transaction() as db:
        report = audit(db, **vars(args))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
