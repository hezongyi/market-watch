"""Recheck recorded close comparisons. No reconstructed prices, no execution."""

import argparse
import json
from decimal import Decimal

from alerts.storage import transaction
from alerts.trading.entry_signal import confirmed
from alerts.trading.models import Account, Event, Revision
from sqlalchemy import select, text


def compare(payload, condition):
    facts = payload["evidence"]
    recorded = payload["outcome"]
    basis = condition.get("basis", "capture")
    direction = facts.get("direction")
    result = dict(
        close_at=payload["close_at"],
        checked_at=payload["checked_at"],
        deadline=payload["deadline"],
        recorded=recorded,
        basis=basis,
        direction=direction,
        comparison="unknown",
    )
    if recorded not in ("hit", "no_cross", "missed") or direction not in ("above", "below"):
        return result
    if condition.get("direction", direction) != direction:
        raise ValueError("direction mismatch")
    if not payload["close_at"] <= payload["checked_at"]:
        raise ValueError("future input")
    keys = ["close", "threshold"]
    if basis in ("trend", "sma20_v1"):
        keys += ["previous", "prior_level"]
    if any(facts.get(k) is None for k in keys):
        return result
    values = {k: Decimal(str(facts[k])) for k in keys}
    if any(not v.is_finite() or v <= 0 for v in values.values()):
        raise ValueError("invalid recorded prices")
    hit = confirmed(
        values["close"],
        values["threshold"],
        direction,
        previous=values.get("previous"),
        prior_level=values.get("prior_level"),
    )
    expected = (
        ("missed" if payload["checked_at"] >= payload["deadline"] else "hit") if hit else "no_cross"
    )
    return dict(
        result,
        prices={k: str(v) for k, v in values.items()},
        recomputed=expected,
        comparison="match" if expected == recorded else "mismatch",
    )


def replay(db, account, plan, version):
    a = db.get(Account, account)
    rev = db.get(Revision, (plan, version))
    if (
        not a
        or a.identity["environment"] != "demo"
        or not rev
        or rev.account_id != account
        or rev.approved_at is None
    ):
        raise ValueError("approved Demo revision required")
    # Older expiry events do not carry a version. Attribute them only when
    # exactly one revision was ever approved, and the expiry followed approval.
    approvals = list(
        db.scalars(
            select(Revision.version)
            .where(
                Revision.account_id == account,
                Revision.plan_id == plan,
                Revision.approved_at.is_not(None),
            )
            .limit(2)
        )
    )
    steps = {s["id"]: s for s in rev.spec["steps"]}
    out = []
    for ev in db.scalars(
        select(Event)
        .where(
            Event.account_id == account,
            Event.plan_id == plan,
            Event.kind.in_(
                (
                    "market_close_checked",
                    "market_rule_blocked",
                    "market_rule_recovered",
                    "command_rejected",
                    "command_succeeded",
                    "plan_expired",
                )
            ),
        )
        .order_by(Event.observed_at, Event.id)
    ):
        p = ev.payload
        if ev.kind.startswith("market_"):
            if p["version"] != version:
                continue
            step = steps[p["step_id"]]
            cond = step["condition"]
            source = cond.get("signal") or cond["capture"]
            if step["intent"]["symbol"] != p["symbol"] or any(
                source.get(k) != p.get(k)
                for k in (
                    "timeframe",
                    "revision_id",
                    "history_version_id",
                    "mapping_id",
                    "calendar",
                )
            ):
                raise ValueError("binding mismatch")
            if cond.get("capture"):
                source = dict(
                    source,
                    direction="above"
                    if step["intent"]["order_type"].startswith("buy")
                    else "below",
                )
            out.append(dict(compare(p, source), symbol=p["symbol"], timeframe=p["timeframe"]))
        elif ev.command_id:
            from alerts.trading.models import Command

            cmd = db.get(Command, ev.command_id)
            if cmd and cmd.plan_id == plan and cmd.account_id == account and cmd.version == version:
                out.append(dict(observed_at=ev.observed_at, event=ev.kind))
        elif p.get("version") == version or (
            ev.kind == "plan_expired"
            and "version" not in p
            and approvals == [version]
            and ev.observed_at >= rev.approved_at
        ):
            out.append(dict(observed_at=ev.observed_at, event=ev.kind))
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--version", required=True, type=int)
    args = parser.parse_args()
    with transaction() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        print(json.dumps(replay(db, args.account, args.plan, args.version), indent=2))
