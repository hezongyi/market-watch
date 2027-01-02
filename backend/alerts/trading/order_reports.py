"""Apply dealer evidence under the account lock. Preserve uncertain outcomes."""

from decimal import Decimal

from sqlalchemy import select

from . import models as m
from .broker_contract import fence, minute_early
from .domain import FRESH_MS, TERMINAL, digest, fail
from .events import event


def verify_pending_expiry(db, acct, cmd, *, clock):
    """Recheck an MT4 expiry discrepancy against a newer exact broker snapshot."""
    from .schemas import Receipt

    snap = acct.snapshot
    prior = cmd.result or {}
    original = prior.get("order") or {}
    expected = cmd.payload.get("pending_until")
    early = bool(expected and minute_early(acct.identity, expected, original.get("expiration")))
    if (
        cmd.account_id != acct.id
        or cmd.state != "unknown"
        or cmd.payload.get("action") != "open"
        or prior.get("protection_violations") != ["pending_expiration_mismatch"]
        or prior.get("broker_verified") is not True
        or prior.get("journal_recovered") is not True
        or prior.get("intent_hash") != digest(cmd.payload)
        or original.get("status") != "pending"
        or not expected
        or (not early and original.get("expiration") != expected + 1000)
        or not snap.get("complete")
        or snap.get("errors")
        or not snap.get("broker_online")
        or snap.get("reconcile_next_snapshot")
        or not snap.get("captured_at")
        or not 0 <= clock() - snap["captured_at"] <= FRESH_MS
        or expected <= clock()
    ):
        return
    if snap["captured_at"] <= cmd.updated_at:
        # Replayed journal receipts repeatedly touch updated_at after each snapshot.
        if not early or not db.scalar(
            select(m.Event.id)
            .where(
                m.Event.command_id == cmd.id,
                m.Event.account_id == acct.id,
                m.Event.kind == "command_unknown",
                m.Event.observed_at < snap["captured_at"],
            )
            .limit(1)
        ):
            return
    orders = [o for o in snap["orders"] if o["ticket"] == original["ticket"]]
    if len(orders) != 1 or orders[0].get("expiration") != expected - (60000 if early else 0):
        return
    current = orders[0]
    if not original.get("open_time") or any(
        current.get(k) != original.get(k)
        for k in (
            "symbol",
            "order_type",
            "open_time",
            "comment",
            "status",
            "lots",
            "open_price",
            "sl",
            "tp",
        )
    ):
        return
    evidence = {k: v for k, v in prior.items() if k != "protection_violations"}
    evidence.update(order=current, journal_order=original, expiry_verified_at=snap["captured_at"])
    receipt(
        db,
        acct,
        acct.generation,
        Receipt(command_id=cmd.id, state="succeeded", evidence=evidence),
        clock=clock,
    )


def receipt(db, acct, generation, body, *, clock):
    fence(acct, generation)
    cmd = db.get(m.Command, body.command_id)
    if not cmd or cmd.account_id != acct.id:
        fail("NOT_FOUND", "Unknown bridge command")
    if cmd.state == "accepted" or cmd.generation is None:
        fail("INVALID_RECEIPT", "Command has never been dispatched")
    evidence = body.model_dump(mode="json")
    event(
        db,
        acct,
        "bridge_receipt",
        evidence,
        key="receipt:" + digest(evidence),
        command_id=cmd.id,
        plan_id=cmd.plan_id,
        occurred_at=body.occurred_at,
    )
    # Late generation receipts and contradictory final results only append evidence.
    not_sent = (
        body.state == "rejected"
        and body.evidence.get("not_submitted") is True
        and body.evidence.get("stage") in {"file_precondition_v1", "ea_preflight_v1"}
        and body.evidence.get("generation") == cmd.generation
        and not body.evidence.get("order")
        and not body.evidence.get("broker_verified")
    )
    recovered = (
        cmd.state == "unknown"
        and body.evidence.get("journal_recovered") is True
        and (not_sent or body.evidence.get("broker_verified") is True)
        and body.evidence.get("intent_hash") == digest(cmd.payload)
    )
    if (cmd.generation != generation and not recovered) or cmd.state in TERMINAL:
        return
    if cmd.state == "unknown" and body.state != "unknown":
        # Explicit result query must return durable terminal journal + broker facts.
        if not recovered:
            return
    if body.state == "rejected" and body.evidence.get("reason") == "MT4 error 132":
        symbol = cmd.payload["symbol"]
        acct.snapshot = {
            **acct.snapshot,
            "broker_halts": {
                **acct.snapshot.get("broker_halts", {}),
                symbol: {"at": clock(), "command": cmd.id},
            },
        }
        event(
            db,
            acct,
            "broker_market_closed",
            {"symbol": symbol},
            command_id=cmd.id,
            plan_id=cmd.plan_id,
        )
    if body.state == "succeeded" and not body.evidence.get("broker_verified"):
        fail("INVALID_RECEIPT", "Success requires broker-verified facts")
    if body.state == "succeeded":
        from .schemas import Order

        fact = Order.model_validate(body.evidence.get("order"))
        if fact.symbol != cmd.payload["symbol"] or body.evidence.get("intent_hash") != digest(
            cmd.payload
        ):
            fail("INVALID_RECEIPT", "Broker evidence does not match the dispatched intent")
        action = cmd.payload["action"]
        if (
            action == "cancel"
            and not cmd.payload.get("expected_identity")
            and body.evidence.get("reason") == "cancellation confirmed by broker history"
        ):
            # A legacy terminal may still replay a history-only match.
            cmd.state = "unknown"
            cmd.updated_at = clock()
            cmd.result = {
                **body.evidence,
                "confirmation_violations": ["legacy_cancellation_identity_missing"],
            }
            event(
                db,
                acct,
                "command_unknown",
                {"reason": "legacy_cancellation_identity_missing"},
                key=f"command:{cmd.id}:legacy-cancel",
                command_id=cmd.id,
                plan_id=cmd.plan_id,
            )
            return
        if (
            action != "open"
            and cmd.payload.get("expected_identity")
            and digest([fact.ticket, fact.order_type, fact.open_time or fact.broker_time])
            != cmd.payload["expected_identity"]
        ):
            cmd.state, cmd.updated_at = "unknown", clock()
            cmd.result = {**body.evidence, "confirmation_violations": ["ticket_identity_changed"]}
            event(
                db,
                acct,
                "command_unknown",
                {"reason": "ticket_identity_changed"},
                key=f"command:{cmd.id}:identity",
                command_id=cmd.id,
                plan_id=cmd.plan_id,
            )
            return
        if action == "cancel" and (
            fact.ticket != cmd.payload["ticket"] or fact.status != "cancelled"
        ):
            cmd.state, cmd.updated_at = "unknown", clock()
            cmd.result = {
                **body.evidence,
                "confirmation_violations": ["cancellation_not_confirmed"],
            }
            event(
                db,
                acct,
                "command_unknown",
                {"reason": "cancellation_not_confirmed"},
                key=f"command:{cmd.id}:confirmation",
                command_id=cmd.id,
                plan_id=cmd.plan_id,
            )
            return
        if action == "close":
            run = db.scalar(select(m.RuleRun).where(m.RuleRun.command_id == cmd.id))
            expected = run.evidence.get("expected_remainder") if run else None
            rest = body.evidence.get("remaining_order")
            if expected and (
                not rest
                or rest.get("status") != "position"
                or not rest.get("ticket")
                or rest["ticket"] != body.evidence.get("remaining_ticket")
                or any(rest.get(k) != expected[k] for k in ("symbol", "order_type"))
                or any(
                    rest.get(k) is None or Decimal(rest[k]) != Decimal(expected[k])
                    for k in ("lots", "open_price", "sl", "tp")
                )
            ):
                cmd.state, cmd.updated_at = "unknown", clock()
                cmd.result = {
                    **body.evidence,
                    "confirmation_violations": ["remainder_protection_mismatch"],
                }
                event(
                    db,
                    acct,
                    "command_unknown",
                    {"reason": "remainder_protection_mismatch"},
                    key=f"command:{cmd.id}:confirmation",
                    command_id=cmd.id,
                    plan_id=cmd.plan_id,
                )
                return
        if action == "modify":
            run = db.scalar(select(m.RuleRun).where(m.RuleRun.command_id == cmd.id))
            expected = run.evidence.get("expected_modification") if run else None
            if expected and (
                (cmd.payload.get("gtc") and not fact.gtc)
                or fact.ticket != expected["ticket"]
                or fact.status != expected["status"]
                or (
                    cmd.payload.get("expected_expiration")
                    and fact.expiration != cmd.payload["expected_expiration"]
                )
                or any(
                    Decimal(getattr(fact, key)) != Decimal(expected[key])
                    for key in ("lots", "open_price", "sl", "tp")
                )
            ):
                cmd.state, cmd.updated_at = "unknown", clock()
                cmd.result = {
                    **body.evidence,
                    "confirmation_violations": ["protection_modification_mismatch"],
                }
                event(
                    db,
                    acct,
                    "command_unknown",
                    {"reason": "protection_modification_mismatch"},
                    key=f"command:{cmd.id}:confirmation",
                    command_id=cmd.id,
                    plan_id=cmd.plan_id,
                )
                return
        if cmd.payload["action"] == "open":
            D = Decimal
            violations = []
            if fact.status not in {"pending", "position"}:
                violations.append("opening_order_not_active")
            if cmd.payload.get("gtc") and fact.status == "pending" and not fact.gtc:
                violations.append("pending_gtc_unverified")
            if cmd.payload.get("pending_until") and fact.status == "pending":
                expected_expiration = (int(cmd.payload["pending_until"]) // 1000) * 1000
                expiry_delta = (
                    (expected_expiration - fact.expiration) if fact.expiration is not None else None
                )
                # Some MT4 servers store pending expiry at minute precision.
                # Earlier expiry is safe only within that known quantization window.
                if (expiry_delta is None or not 0 <= expiry_delta < 60_000) and not minute_early(
                    acct.identity, expected_expiration, fact.expiration
                ):
                    violations.append("pending_expiration_mismatch")
            from .reconciliation import pending_fill_matches

            scale_batch = False
            if cmd.payload.get("pending_until") and fact.status == "position":
                scale_run = db.scalar(select(m.RuleRun).where(m.RuleRun.command_id == cmd.id))
                scale_batch = bool(
                    scale_run and (scale_run.evidence.get("scale") or {}).get("batch")
                )
            immediate_fill = bool(
                (cmd.payload.get("gtc") or cmd.payload.get("pending_until"))
                and fact.status == "position"
                and fact.order_type == cmd.payload["order_type"].split("_")[0]
                and pending_fill_matches(fact.model_dump(), cmd.id)
                and (origin := db.get(m.Revision, (cmd.plan_id, cmd.version)))
                and (
                    scale_batch
                    or cmd.payload.get("gtc")
                    or origin.spec.get("opening_policy_v3")
                    or origin.spec.get("opening_policy_v2")
                    or origin.spec["steps"][0].get("initial_stop_v1")
                    or ((origin.spec["steps"][0].get("condition") or {}).get("signal") or {}).get(
                        "trend_pending_v1"
                    )
                )
            )
            if (fact.order_type != cmd.payload["order_type"] and not immediate_fill) or D(
                fact.lots
            ) != D(cmd.payload["lots"]):
                violations.append("opening_quantity_or_direction_changed")
            if D(fact.sl) <= 0:
                violations.append("initial_protection_missing")
            elif D(fact.sl) != D(cmd.payload["sl"]):
                violations.append("initial_sl_changed")
            if D(fact.tp) != D(cmd.payload.get("tp", "0")):
                violations.append("initial_tp_changed")
            market = cmd.payload["order_type"] in {"buy", "sell"}
            if fact.status == "position" and cmd.plan_id:
                revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
                from .order_target import logical_entry

                if (
                    revision
                    and (
                        revision.spec.get("opening_policy_v3")
                        or revision.spec.get("opening_policy_v2")
                    )
                    and logical_entry(db, revision, cmd)
                ):
                    from .opening_execution import fill_violation

                    violation = fill_violation(
                        (
                            revision.spec.get("opening_policy_v3")
                            or revision.spec.get("opening_policy_v2")
                        ),
                        cmd.payload,
                        fact.open_price,
                    )
                    if violation:
                        violations.append(violation)
            if not immediate_fill and abs(D(fact.open_price) - D(cmd.payload["price"])) > (
                D(cmd.payload["max_deviation"]) if market else D(0)
            ):
                violations.append("opening_price_outside_approved_limit")
            rule = next(
                (r for r in acct.snapshot.get("instruments", []) if r["symbol"] == fact.symbol),
                None,
            )
            if not rule:
                violations.append("filled_risk_unknown")
            if rule and D(fact.sl) > 0:
                from ..capabilities.context import CapabilityError
                from .money import usd_tick_value

                try:
                    rate = usd_tick_value(acct, rule, clock())
                except CapabilityError:
                    rate = None
                    violations.append("filled_currency_conversion_unknown")
                if rate is not None:
                    risk = max(
                        D(0),
                        (D(fact.open_price) - D(fact.sl))
                        * (1 if fact.order_type.startswith("buy") else -1),
                    )
                    risk = risk / D(rule["tick_size"]) * D(fact.lots) * rate
                    revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
                    from .order_target import entry_cost

                    if costs := entry_cost(db, acct, revision, cmd):
                        from .opening_policy import fee_usd

                        risk += fee_usd(acct, costs, fact.lots, clock(), fact.commission)
                    if risk > D(cmd.payload["max_loss_usd"]):
                        violations.append("filled_risk_outside_approved_limit")
                    total = risk
                    for other in acct.snapshot.get("orders", []):
                        if other["ticket"] == fact.ticket:
                            continue
                        contract = next(
                            (
                                r
                                for r in acct.snapshot.get("instruments", [])
                                if r["symbol"] == other["symbol"]
                            ),
                            None,
                        )
                        contract = contract or other.get("valuation")
                        if (
                            not contract
                            or D(contract["tick_size"]) <= 0
                            or D(contract["tick_value"]) <= 0
                            or D(other["sl"]) <= 0
                        ):
                            violations.append("filled_account_risk_unknown")
                            break
                        try:
                            from .money import reserved_fee

                            other_tick = usd_tick_value(acct, contract, clock())
                            total += reserved_fee(acct, other, clock())
                        except CapabilityError:
                            violations.append("filled_account_risk_unknown")
                            break
                        total += (
                            max(
                                D(0),
                                (D(other["open_price"]) - D(other["sl"]))
                                * (1 if other["order_type"].startswith("buy") else -1),
                            )
                            / D(contract["tick_size"])
                            * other_tick
                            * D(other["lots"])
                        )
                    revision = db.get(m.Revision, (cmd.plan_id, cmd.version))
                    from .group_risk import verify_fill

                    try:
                        verify_fill(db, acct, cmd, revision.spec, fact.ticket, risk)
                    except CapabilityError as exc:
                        violations.append(
                            "filled_group_risk_outside_approved_limit"
                            if exc.code == "GROUP_RISK_LIMIT"
                            else "filled_group_risk_unknown"
                        )
                    if total > D(revision.spec["max_account_risk_usd"]):
                        violations.append("filled_account_risk_outside_approved_limit")
            if violations:
                cmd.state, cmd.updated_at = "unknown", clock()
                cmd.result = {**body.evidence, "protection_violations": violations}
                event(
                    db,
                    acct,
                    "command_unknown",
                    {
                        "reason": "broker_result_outside_approved_protection",
                        "violations": violations,
                    },
                    key=f"command:{cmd.id}:protection",
                    command_id=cmd.id,
                    plan_id=cmd.plan_id,
                )
                return
    changed = cmd.state != body.state
    cmd.state, cmd.result, cmd.updated_at = body.state, body.evidence, clock()
    if changed and body.state == "succeeded" and acct.snapshot:
        from .positions import confirmed
        from .reconciliation import record_snapshot

        db.flush()
        confirmed(db, cmd)
        from .manual import record as manual_record

        manual_record(db, acct, cmd)
        record_snapshot(db, acct, acct.snapshot, check_protection=False)
        observed_order = body.evidence.get("remaining_order") or body.evidence["order"]
        direct = (
            action == "open"
            and db.get(m.Plan, cmd.plan_id).state == "direct"
            and db.get(m.ConditionState, (cmd.plan_id, cmd.version, "entry"))
        )
        acct.snapshot = {
            **acct.snapshot,
            "reconcile_next_snapshot": {
                "at": cmd.updated_at,
                "order": observed_order,
                **({"direct_part": cmd.id} if direct else {}),
                **(
                    {"protection_modify": True, "command_id": cmd.id}
                    if action == "modify" and expected
                    else {}
                ),
            },
        }
    if changed and body.state != "executing":
        event(
            db,
            acct,
            "command_" + body.state,
            {"state": body.state, "result": body.evidence},
            key=f"command:{cmd.id}:{body.state}",
            command_id=cmd.id,
            plan_id=cmd.plan_id,
            occurred_at=body.occurred_at,
        )
