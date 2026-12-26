"""Replay ordered opening observations. Never infer a path from one snapshot."""

from decimal import Decimal as D

from .domain import FRESH_MS, digest, fail
from .opening_policy import binding, fmt


def crossed_invalid(p, bid, ask):
    d = p["direction"]
    exit_price = bid if d == 1 else ask
    return (p.get("sl") is not None and d * (exit_price - D(p["sl"])) <= 0) or bool(
        D(p["tp"]) and d * (exit_price - D(p["tp"])) >= 0
    )


def observe(p, state, stamp, bid, ask, spread):
    """A confirmed branch change is monotone, even if the market comes back."""
    if state.get("terminal") or stamp < p["start"] or stamp >= p["window"]:
        return
    if not 0 < bid <= ask:
        state.update(terminal="review", reason="OPENING_INCOMPLETE")
        return
    d = p["direction"]
    q = ask if d == 1 else bid
    x = (q - D(p["price"])) * d * (1 if p["stop"] else -1)
    state.setdefault("first", [stamp, fmt(bid), fmt(ask)])
    state.update(
        count=state.get("count", 0) + 1,
        last=[stamp, fmt(bid), fmt(ask)],
        peak=fmt(max(x, D(state.get("peak", "0")))),
    )
    wide = ask - bid > spread
    state["stable"] = 0 if wide else state.get("stable", 0) + 1
    if crossed_invalid(p, bid, ask):
        state.update(terminal="review", reason="OPENING_INVALID")
        return
    if wide:
        # Both sides past the same threshold prove a directional move.
        # A straddled threshold cannot prove which side initiated the move.
        alternate = ((bid if d == 1 else ask) - D(p["price"])) * d * (1 if p["stop"] else -1)
        for threshold in {D(0), D(p["a"]), D(p["b"])}:
            if min(x, alternate) <= threshold <= max(x, alternate):
                # A single ambiguous first touch can converge to the same chase decision
                # only if neither interpretation can have crossed A, returned, or hit B.
                safe = (
                    not state.get("uncertain")
                    and not state.get("touched")
                    and p["choice"]["strategy"] in {"chase", "improve"}
                    and min(x, alternate) <= 0 <= max(x, alternate) < D(p["a"])
                )
                state.update(
                    uncertain=True, recoverable=safe, ambiguous=[stamp, fmt(bid), fmt(ask)]
                )
                return
    if state.get("recoverable"):
        if wide or not 0 < x < D(p["a"]):
            state["recoverable"] = False
        elif state["stable"] >= 2:
            state["converged"] = True
    if x < 0 and not state.get("touched"):
        return
    if x < 0:
        state.update(terminal="skip", reason="OPENING_RETURNED")
        return
    state["touched"] = True
    choice = p["choice"]
    if choice["strategy"] == "original_only":
        state.update(terminal="skip", reason="OPENING_TOUCHED")
    elif x > D(p["b"] or 0) and p["retest"]:
        state.update(terminal="skip", reason="OPENING_BEYOND_LIMIT")
    elif choice["strategy"] == "retest" or x > D(p["a"]) or state.get("branch") == "retest":
        if not p["retest"]:
            state.update(terminal="skip", reason="OPENING_BEYOND_LIMIT")
        elif d * (q - D(p["retest"])) > 0:
            state.update(branch="retest", passed=True)
        elif state.get("passed"):
            state.update(terminal="skip", reason="OPENING_RETURNED")
        else:
            state["branch"] = "wait"
    else:
        state["branch"] = "market"


def replay(p, previous, tape, at, spread, captured_at=None):
    state = dict(previous)
    if at < p["start"] or state.get("terminal") or state.get("ordinary"):
        return state
    if not tape:
        if at >= p["window"]:
            state.update(terminal="review", reason="OPENING_INCOMPLETE")
        return state
    seq = tape["sequence"]
    base = seq - len(tape["ticks"])
    cursor = state.get("cursor")
    if (
        tape["since"] >= p["start"]
        or base < 0
        or state.get("epoch", tape["epoch"]) != tape["epoch"]
        or (cursor is not None and not base <= cursor <= seq)
        or (cursor is None and base and (not tape["ticks"] or tape["ticks"][0][0] >= p["start"]))
    ):
        state.update(terminal="review", reason="OPENING_INCOMPLETE")
        return state
    if cursor is not None and cursor > base and state.get("tail"):
        stamp, bid, ask = tape["ticks"][cursor - base - 1]
        if state["tail"] != [stamp, fmt(D(bid)), fmt(D(ask))]:
            state.update(terminal="review", reason="OPENING_INCOMPLETE")
            return state
    for stamp, bid, ask in tape["ticks"][0 if cursor is None else cursor - base :]:
        if (
            stamp > at
            or stamp < state.get("stamp", tape["since"])
            or (captured_at and stamp > captured_at)
        ):
            state.update(terminal="review", reason="OPENING_INCOMPLETE")
            break
        state["stamp"] = stamp
        state["tail"] = [stamp, fmt(D(bid)), fmt(D(ask))]
        observe(p, state, stamp, D(bid), D(ask), spread)
    state.update(cursor=seq, epoch=tape["epoch"])
    if at >= p["window"] and not state.get("terminal"):
        # Allow two snapshot cycles to prove coverage. No trading during this grace.
        if captured_at and 0 < p["window"] - captured_at <= FRESH_MS and at < p["window"] + 2500:
            return state
        if (
            state.get("count", 0) < 2
            or state.get("uncertain")
            or (captured_at or 0) < p["window"]
            or not 0 <= at - (captured_at or 0) <= FRESH_MS
            or state["last"][0] < p["window"] - FRESH_MS
        ):
            state.update(terminal="review", reason="OPENING_INCOMPLETE")
        elif state.get("touched"):
            state.update(terminal="skip", reason="OPENING_TIMEOUT")
        else:
            state["ordinary"] = True
    return state


def update(db, acct, plan, spec, prep, at):
    from .service import event

    p = getattr(spec, "opening_policy_v3", None) or spec.opening_policy_v2
    tape = acct.snapshot.get("opening_tapes", {}).get(p["symbol"])
    old = prep.value.get("opening", {})
    from .broker_sessions import conflicts

    if p.get("clock"):
        from .opening_clock import resolve

        if old.get("terminal"):
            return old
        if old.get("ordinary") and at >= p["deadline"]:
            state = dict(old, terminal="skip", reason="OPENING_TIMEOUT")
            prep.value = {**prep.value, "opening": state}
            return state
        if old.get("ordinary"):
            return old
        state = resolve(db, acct, p, old, prep.value.get("started_at"), at)
        if (
            state.get("start")
            and not state.get("terminal")
            and tape
            and acct.snapshot.get("broker_online")
            and acct.snapshot.get("ea_online")
        ):
            state = replay(
                {**p, **state},
                state,
                tape,
                at,
                D(spec.steps[0].intent.max_spread),
                acct.snapshot.get("captured_at"),
            )
    elif (
        at >= p["start"]
        and not old.get("ordinary")
        and not old.get("terminal")
        and conflicts(
            db, acct, p["symbol"], p["start"], p["window"], at, p["source"].get("session_revision")
        )
    ):
        state = {**old, "terminal": "review", "reason": "OPENING_INCOMPLETE"}
    else:
        state = replay(
            p, old, tape, at, D(spec.steps[0].intent.max_spread), acct.snapshot.get("captured_at")
        )
    if p.get("clock") and state.get("ordinary") and at >= p["deadline"]:
        state.update(terminal="skip", reason="OPENING_TIMEOUT")
    if state.get("uncertain") and state.get("terminal") == "skip":
        state.update(terminal="review", reason="OPENING_SPREAD_UNCERTAIN")
    if state != old:
        prep.value = {**prep.value, "opening": state}
        if any(
            state.get(k) != old.get(k)
            for k in (
                "expected",
                "branch",
                "candidate",
                "start",
                "window",
                "first",
                "terminal",
                "ordinary",
            )
        ):
            event(db, acct, "opening_observed", state, plan_id=plan.id)
    return state


def finish(db, plan, acct, spec, state):
    from .pending_entry import _state
    from .service import event

    skip = state["terminal"] == "skip"
    plan.state = "expired" if skip else "stopped"
    _state(
        db,
        plan,
        spec.steps[0],
        dict(
            status="completed" if skip else "needs_review",
            reason=state["reason"],
            consumed=skip,
            confirmed=skip,
            filled=False,
            opening=state,
        ),
    )
    event(
        db,
        acct,
        "plan_expired" if skip else "management_blocked",
        {"reason": "opening_skipped" if skip else state["reason"], "opening": state},
        plan_id=plan.id,
        key=f"opening-ended:{plan.id}:{plan.approved_version}",
    )


def reprice(p, state, intent, q):
    branch = state.get("branch", "original")
    side = "buy" if p["direction"] == 1 else "sell"
    terms = dict(order_type=p["order_type"], price=p["price"], max_deviation=intent.max_deviation)
    if branch == "wait":
        fail("OPENING_WAIT", "等待越过回踩挂单价")
    if branch == "retest":
        terms.update(order_type=side + "_limit", price=p["retest"])
    if branch == "market":
        d = p["direction"]
        room = d * (D(p["limit"]) - q) if p["stop"] else d * (D(p["price"]) - q)
        tick = D(p["tick"])
        allowed = (min(D(intent.max_deviation), room) // tick) * tick
        if allowed <= 0:
            fail("OPENING_WAIT", "等待可控成交偏离")
        terms.update(order_type=side, price=fmt(q), max_deviation=fmt(allowed))
    return terms


def same_partition(p, reference, execution):
    """Touch, last permitted chase price and invalidation must agree on both feeds."""
    levels = {D(p["price"]), D(p["limit"])}
    for key in ("retest", "boundary"):
        if p.get(key):
            levels.add(D(p[key]))
    return all(reference.compare(level) == execution.compare(level) for level in levels)


def prepare(db, acct, plan, spec, prep, at):
    from .entry_session import require_pending
    from .entry_signal import check_pending_side
    from .market_basis import reference_quote

    p = getattr(spec, "opening_policy_v3", None) or spec.opening_policy_v2
    step = spec.steps[0]
    if (
        not prep
        or prep.value.get("pending_policy")
        != ("opening_policy_v3" if p.get("clock") else "opening_policy_v2")
        or (
            not prep.value.get("started_at")
            or prep.value["started_at"] >= (p.get("deadline") or p.get("start"))
            or p["account"] != acct.id
            or digest(acct.identity) != p["identity"]
        )
    ):
        fail("OPENING_POLICY", "开市授权与当前账户或时段不一致")
    if p.get("clock"):
        state = update(db, acct, plan, spec, prep, at)
        if state.get("terminal"):
            fail("OPENING_ENDED", "开市机会已结束或需核对")
        if not state.get("start"):
            fail("OPENING_WAIT", "等待首次恢复交易")
        p = {**p, **{k: state[k] for k in ("start", "window", "until")}}
    if at < p["start"]:
        fail("MARKET_CLOSED", "等待开市")
    from .broker_sessions import status

    session = status(acct, p["symbol"], at)
    if p.get("clock") and (not session or session["phase"] != "open"):
        fail("OPENING_WAIT", "等待本品种恢复交易")
    if not p.get("clock") and p["source"].get("session_revision"):
        if not session:
            fail("OPENING_WAIT", "等待 MT4 更新合约时段")
        if session["revision"] != p["source"]["session_revision"]:
            fail("SOURCE_BINDING_CHANGED", "MT4 合约时段已变更，请重新核验")
    source = binding(db, acct, p["symbol"])
    if (
        not source
        or source[0].id != p["source"]["revision_id"]
        or source[3] != p["source"]["calendar_digest"]
    ):
        fail("SOURCE_BINDING_CHANGED", "交易日历或自建行情已更新")
    if not p.get("clock"):
        state = update(db, acct, plan, spec, prep, at)
    if state.get("terminal"):
        fail("OPENING_ENDED", "开市机会已结束或需核对")
    if at >= p["window"] and not state.get("ordinary"):
        fail("OPENING_WAIT", "等待开市窗口末尾的报价核对")
    require_pending(db, acct, step, at)
    quote = acct.snapshot["quotes"][p["symbol"]]
    q = D(quote["ask" if p["direction"] == 1 else "bid"])
    if not state.get("ordinary"):
        tape = acct.snapshot.get("opening_tapes", {}).get(p["symbol"])
        if (
            not acct.snapshot.get("opening_agent_v2")
            or not tape
            or (
                state.get("uncertain")
                and not (
                    state.get("recoverable")
                    and state.get("converged")
                    and state.get("branch") == "market"
                )
            )
            or state.get("stable", 0) < 2
            or not 0 <= at - state["last"][0] <= FRESH_MS
            or any(D(state["last"][i]) != D(quote[k]) for i, k in ((1, "bid"), (2, "ask")))
        ):
            fail("OPENING_WAIT", "等待开市报价稳定")
        if state.get("branch") == "market" and not tape["bounded_market"]:
            fail("OPENING_POLICY", "当前终端无法限制市价偏离")
        ref = reference_quote(db, acct, p["symbol"], p["source"], at)
        side = "ask" if p["direction"] == 1 else "bid"
        if (
            not ref.get(side)
            or ref["observed_at"] < p["start"]
            or (
                abs(D(ref[side]) - q) > D(step.intent.max_deviation)
                or not same_partition(p, D(ref[side]), q)
            )
        ):
            fail("OPENING_WAIT", "等待自建行情和券商报价一致")
        if state.get("uncertain"):
            if ref["observed_at"] < state["last"][0]:
                fail("OPENING_WAIT", "等待自建行情确认异常点差后的有效报价")
            from .service import event

            state = {**state, "uncertain": False, "recoverable": False, "recovered_at": at}
            prep.value = {**prep.value, "opening": state}
            event(db, acct, "opening_recovered", state, plan_id=plan.id)
    terms = reprice(p, state, step.intent, q)
    if terms["order_type"] not in {"buy", "sell"}:
        check_pending_side(terms, quote, at)
    return terms, state


def adjust_dispatch(db, acct, plan, spec, prep, cmd, at):
    """One unsent command under the account lock. Never mutate dispatched evidence."""
    from .initial import check_entry_risk
    from .order_target import budget_entry
    from .service import event

    if cmd.generation is not None or cmd.state != "accepted" or plan.state != "active":
        fail("OPENING_POLICY", "开市指令已派发或计划已停用")
    terms, state = prepare(db, acct, plan, spec, prep, at)
    p = getattr(spec, "opening_policy_v3", None) or spec.opening_policy_v2
    step = spec.steps[0]
    payload = {**cmd.payload, **terms}
    payload.pop("pending_until", None)
    if terms["order_type"] not in {"buy", "sell"}:
        payload["pending_until"] = (
            (state.get("until") or p.get("until"))
            if state.get("branch") == "retest"
            else spec.bounded(spec.entry_deadline or spec.expires_at)
        )
    if step.initial_stop_v1:
        from .candle_stop import resolve_entry
        payload["sl"]=resolve_entry(db,acct,plan,step,at)["sl"]
    budget = budget_entry(acct, spec, step, payload, at)
    prep.value = {**prep.value, "opening_budget": budget}
    payload["lots"] = budget["lots"]
    check_entry_risk(acct, spec, step, payload, at)
    if payload != cmd.payload:
        event(
            db,
            acct,
            "opening_repriced",
            {
                "previous": digest(cmd.payload),
                "current": digest(payload),
                "branch": state.get("branch", "original"),
                "budget": budget,
                **terms,
            },
            command_id=cmd.id,
            plan_id=plan.id,
        )
        cmd.payload = payload


def cancel_retest(p, order, snapshot, at):
    if not p or not p["retest"] or not p["stop"] or not order["order_type"].endswith("_limit"):
        return False
    quote = snapshot.get("quotes", {}).get(p["symbol"])
    if not quote or not 0 <= at - quote["observed_at"] <= FRESH_MS:
        return False
    bid, ask = D(quote["bid"]), D(quote["ask"])
    q = ask if p["direction"] == 1 else bid
    return reached({**p,"sl":order["sl"]} if p.get("dynamic_stop") else p, bid, ask, q)


def reached(p, bid, ask, q):
    return crossed_invalid(p, bid, ask) or p["direction"] * (q - D(p["price"])) > D(p["b"])


def monitor_retest(db, acct, plan, spec, preparation, cmd, at):
    """Remember invalidation even while another command blocks cancellation."""
    from .service import event

    guard = preparation.value.get("opening_dispatch") or {}
    if guard.get("branch") != "retest" or preparation.value.get("retest_cancel"):
        return
    if cmd.state in {"rejected", "expired"}:
        return
    order = (cmd.result or {}).get("order") or {}
    if cmd.state == "succeeded" and (
        order.get("status") != "pending"
        or not any(
            o["ticket"] == order["ticket"] and o["status"] == "pending"
            for o in acct.snapshot.get("orders", [])
        )
    ):
        return
    p = getattr(spec, "opening_policy_v3", None) or spec.opening_policy_v2
    if p.get("dynamic_stop"):
        p={**p,"sl":cmd.payload["sl"]}
    tape = acct.snapshot.get("opening_tapes", {}).get(p["symbol"])
    from .broker_sessions import exceptions, status

    cursor = preparation.value.get("retest_cursor", guard["cursor"])
    session = status(acct, p["symbol"], at) if p.get("clock") else None
    until = (cmd.payload.get("pending_until") or at) if p.get("clock") else at
    opening = preparation.value.get("opening", {})
    start = opening.get("start", at)
    reason = None
    if (
        not tape
        or (
            p.get("clock")
            and (
                tape.get("tradable") is None
                or not all(tape["tradable"][cursor - tape["sequence"] + len(tape["ticks"]) :])
                or not session
                or session["phase"] not in {"open", "waiting", "confirming"}
                or p["symbol"] not in acct.snapshot["broker_sessions"].get("symbols", {})
                or not session.get("trade")
                or not session.get("quote")
                or not acct.snapshot.get("broker_online")
                or not acct.snapshot.get("ea_online")
                or not 0 <= at - acct.snapshot["captured_at"] <= FRESH_MS
                or not 0 <= at - session["observed_at"] <= 7200000
                or not any(
                    i["symbol"] == p["symbol"] and i["trade_allowed"]
                    for i in acct.snapshot.get("instruments", [])
                )
                or (session["next_boundary"] and session["next_boundary"] < until)
                or any(a < until and b > start for a, b in exceptions(db, p["symbol"]))
                or p["symbol"] in acct.snapshot.get("broker_halts", {})
            )
        )
        or tape["epoch"] != guard["epoch"]
        or not 0 <= tape["sequence"] - cursor <= len(tape["ticks"])
    ):
        reason = "OPENING_INCOMPLETE"
    else:
        base = tape["sequence"] - len(tape["ticks"])
        previous = preparation.value.get("retest_stamp", 0)
        for stamp, raw_bid, raw_ask in tape["ticks"][cursor - base :]:
            bid, ask = D(raw_bid), D(raw_ask)
            if not previous <= stamp <= at or not 0 < bid <= ask:
                reason = "OPENING_INCOMPLETE"
                break
            previous = stamp
            if reached(p, bid, ask, ask if p["direction"] == 1 else bid):
                reason = "OPENING_INVALID"
                break
        if tape["sequence"] != cursor:
            preparation.value = {
                **preparation.value,
                "retest_cursor": tape["sequence"],
                "retest_stamp": previous,
            }
    if reason:
        preparation.value = {**preparation.value, "retest_cancel": at, "retest_reason": reason}
        event(
            db,
            acct,
            "opening_retest_invalid",
            {"ticket": order.get("ticket"), "reason": reason},
            plan_id=plan.id,
            command_id=cmd.id,
        )


def fill_violation(policy, payload, price):
    """Use frozen protections, never a later SL moved by position management."""
    d = policy["direction"]
    actual = D(price)
    if payload["order_type"].endswith("_limit") and d * (actual - D(payload["price"])) > 0:
        return "opening_price_outside_approved_limit"
    risk = d * (actual - D(payload["sl"] if policy.get("dynamic_stop") else policy["sl"]))
    if risk <= 0:
        return "opening_invalid_stop_direction"
    reward = d * (D(policy["tp"]) - actual)
    minimum = D(policy["choice"].get("min_rr") or 0)
    if (D(policy["tp"]) and reward <= 0) or (minimum and reward < minimum * risk):
        return "opening_reward_below_minimum"
    return None


def preflight(db, acct, plan, spec, prep, at, inflight):
    """Non-authorizing last-minute check. Do not reserve funds or send commands."""
    from ..capabilities.context import CapabilityError
    from .broker_sessions import conflicts
    from .opening_policy import estimates
    from .service import event

    p = getattr(spec, "opening_policy_v3", None) or spec.opening_policy_v2
    expected = prep.value.get("opening", {}).get("expected", p.get("expected") or p.get("start"))
    if (expected and at < expected - 60000) or at - prep.value.get("checked_opening", 0) < (
        60000 if not expected or at >= expected else 5000
    ):
        return
    snap = acct.snapshot
    issues = []
    if not acct.enabled or not all(
        snap.get(k) for k in ("ea_online", "broker_online", "trading_allowed", "complete")
    ):
        issues.append("交易权限或连接")
    if inflight:
        issues.append("在途指令")
    tape = snap.get("opening_tapes", {}).get(p["symbol"])
    if (
        not tape
        or not snap.get("opening_agent_v2")
        or not 0 <= at - snap.get("captured_at", 0) <= FRESH_MS
    ):
        issues.append("报价观察")
    elif D(p["a"]) and not tape["bounded_market"]:
        issues.append("市价偏离")
    if not all(
        snap.get(k)
        for k in ("pending_expiry_receipt_v1", "pending_expiry_v1", "split_pending_expiry_v1")
    ):
        issues.append("挂单到期")
    try:
        src = binding(db, acct, p["symbol"])
        if (
            not src
            or src[0].id != p["source"]["revision_id"]
            or src[3] != p["source"]["calendar_digest"]
            or (
                not p.get("clock")
                and conflicts(
                    db,
                    acct,
                    p["symbol"],
                    p["start"],
                    p["window"],
                    at,
                    p["source"].get("session_revision"),
                )
            )
        ):
            issues.append("日历或行情版本")
        if src and hasattr(src[0], "composite_id"):
            from .opening_policy import last_bar

            try:
                _, bar = last_bar(db, src[0], "M1", p["reference"]["at"] + 60000, at)
                if bar["end"] < p["reference"]["at"] - 900000:
                    issues.append("行情覆盖")
            except (ValueError, CapabilityError):
                issues.append("行情覆盖")
        rows = estimates(acct, spec, at, db=db)
        if p.get("dynamic_stop") and any(not r.get("sl") or r.get("historical") for r in rows):
            issues.append("等待开市止损依据")
        elif any(r.get("unavailable") for r in rows):
            issues.append("合约、预算或保证金")
    except (CapabilityError, ValueError):
        issues.append("行情或合约")
    if prep.value.get("opening_checks") != issues:
        event(
            db,
            acct,
            "opening_preflight",
            dict(checks=issues, expected=expected, window=p.get("window")),
            plan_id=plan.id,
        )
    prep.value = {**prep.value, "opening_checks": issues, "checked_opening": at}
