"""All plans share one clock, account, dealer, authorization ledger and OMS worker."""

from copy import deepcopy
from decimal import Decimal

from sqlalchemy import select

from .. import storage as st
from ..trading import models as m
from ..trading.domain import digest, fail
from .freeze import compatible, freeze, stamp

DIRECTORY = {"L04": "联合额度与归属", "L05": "未决与保护优先", "L07": "多档跳价风险"}


def capture_account(db, acct, q):
    from .current import rolling_issue

    if not compatible(db, acct, q.snapshot):
        fail("VERSION_CONFLICT", "账户快照已变化，请刷新")
    at = st.now_ms()
    plans = db.scalars(
        select(m.Plan)
        .where(
            m.Plan.account_id == acct.id,
            m.Plan.state.in_(("active", "approved", "paused_entries", "expiring", "expired")),
        )
        .order_by(m.Plan.id)
        .limit(21)
    ).all()
    if len(plans) > 20:
        fail("LIMIT", "联合演练最多 20 个关联计划，未执行部分模拟")
    covered = set()
    inputs = []
    coverage = []
    missing = []
    blockers = set()
    for i, row in enumerate(plans):
        if not row.approved_version:
            missing.append(f"计划 {i + 1} 没有生效版本")
            continue
        target = q.model_copy(
            update=dict(
                plan_id=row.id,
                version=row.approved_version,
                mode="quick",
                origin="current",
                snapshot=type(q.snapshot)(**stamp(acct)),
            )
        )
        data = freeze(db, acct, target, at=at, namespace=f"{i + 1}-", ownership=covered)
        if not data["missing"] and all(
            o["status"] == "pending" for o in data.get("current", {}).get("orders", [])
        ):
            if issue := rolling_issue(data):
                data["missing"].append(issue)
        blockers.update(data["check"]["blockers"])
        coverage.append(
            dict(
                plan_id=row.id,
                version=row.approved_version,
                symbol=data["check"]["symbol"],
                missing=data["missing"],
            )
        )
        if data["missing"]:
            missing.append(f"计划 {i + 1} · " + "、".join(data["missing"]))
        else:
            inputs.append(data)
    if len(plans) < 2:
        missing.append("至少需要两份关联计划")
    if covered != {o["ticket"] for o in acct.snapshot.get("orders", [])}:
        missing.append("存在未核实归属的订单")
    return dict(
        at=at,
        check=dict(stamp=stamp(acct), symbol="账户联合", blockers=sorted(blockers), checked_at=at),
        origin="current",
        version=None,
        plan_id=None,
        coverage=coverage,
        missing=missing,
        digest=digest(coverage),
        members=inputs if not missing else [],
    )


def initialize(run, members):
    from .current import restore
    from .example import ACCOUNT, seed, start
    from .terminal import VirtualTerminal

    st.bootstrap(run.engine)
    markets = {}
    run.member_inputs = {}
    snap = run.terminal.snapshot()
    run.terminal.close()
    snap.update(orders=[], history=[], instruments=[])
    for data in members:
        symbol = data["contract"]["symbol"]
        frame = data["source"]["timeframe"]
        run.tape._closed[symbol, frame] = data["bars"].copy()
        if symbol not in markets:
            markets[symbol] = data
            snap["instruments"].append(data["contract"])
            run.tape.quote(symbol, data["quote"]["bid"], data["quote"]["ask"])
        elif markets[symbol]["source"].get("revision_id") != data["source"].get("revision_id"):
            raise ValueError("Conflicting source revisions")
        for k in ("orders", "history"):
            snap[k].extend(data.get("current", {}).get(k, []))
    snap["quotes"] = deepcopy(run.tape.quotes)
    run.terminal = VirtualTerminal(run.tape, snap)
    with run.factory.begin() as db:
        suffixes = {}
        for i, (symbol, data) in enumerate(markets.items()):
            suffixes[symbol] = suffix = "" if not i else str(i)
            signal = data["spec"]["steps"][0]["condition"]["signal"]
            seed(
                db,
                snap,
                data["bars"][0]["start"],
                symbol=symbol,
                at=run.tape.at,
                composite=signal["composite_id"],
                revision=signal["revision_id"],
                suffix=suffix,
            )
        for i, data in enumerate(members):
            spec = deepcopy(data["spec"])
            suffix = suffixes[data["contract"]["symbol"]]
            spec["steps"][0]["condition"]["signal"].update(
                mapping_id="map" + suffix, history_version_id="past" + suffix
            )
            if data.get("current"):
                db.get(m.Account, ACCOUNT).sequence = data["current"]["sequence"]
                restore(db, data["current"], spec)
                ident = data["current"]["facts"][m.Plan.__tablename__][0]["id"]
            else:
                ident = start(db, spec, str(i))
            run.member_inputs[ident] = data
    return markets


def audit(run, actions, trace, label):
    from ..trading.domain import ACTIVE
    from ..trading.group_risk import exposure
    from ..trading.supervision import key
    from .example import ACCOUNT

    with run.factory.begin() as db:
        acct = db.get(m.Account, ACCOUNT)
        risk, _ = exposure(acct, set(), run.tape.at)
        unresolved = db.query(m.Command).filter(m.Command.state.in_(ACTIVE)).count()
        plans = db.query(m.Plan).all()
        states = {p.id: p.state for p in plans}
        # Only credit an explicit decision from this tick and approved revision.
        blocked = {}
        for plan in plans:
            check = db.get(st.Preference, key(plan))
            if (
                plan.state == "active"
                and check
                and check.value.get("last_checked_at") == run.tape.at
                and check.value.get("reason") in {"ACCOUNT_RISK_LIMIT", "GROUP_RISK_LIMIT"}
                and not db.query(m.Command).filter_by(plan_id=plan.id).first()
            ):
                blocked[plan.id] = check.value["reason"]
        owners = {}
        for cmd in db.query(m.Command).filter_by(state="succeeded"):
            if cmd.payload["action"] == "open":
                key = cmd.result["order"]["ticket"]
                if key in owners:
                    raise ValueError("Duplicate ticket")
                owners[key] = cmd.plan_id
        orders = [
            {k: o[k] for k in ("ticket", "symbol", "status", "lots", "open_price", "sl", "tp")}
            for o in acct.snapshot["orders"]
        ]
        for o in orders:
            o["plan_id"] = owners.get(o["ticket"])
        trace.append(
            dict(
                at=run.tape.at,
                quote=run.tape.quotes[run.symbol],
                quotes=deepcopy(run.tape.quotes),
                state=label,
                orders=orders,
                actions=actions,
                risk=str(risk),
                unresolved=unresolved,
                plans=states,
                risk_blocks=blocked,
            )
        )
    return risk, unresolved, orders


def run_joint(data):
    from ..capabilities.context import CapabilityError
    from .scenarios import scenario
    from .verdict import case, public_trace, summarize

    results = []
    members = data["members"]
    base = dict(members[0], reserved_slots=0, reserved_risk="0")
    for code, title in DIRECTORY.items():
        trace = []
        try:
            with scenario(base) as run:
                markets = initialize(run, members)
                answer = exercise(run, markets, members, code, trace, gap=code == "L07")
            if code == "L04" and answer[0] == "passed":
                # A group limit can also reject a plan on its own. Re-run
                # blocked members alone only after closing the shared world.
                for ident in trace[0]["risk_blocks"]:
                    data = run.member_inputs[ident]
                    with scenario(dict(data, reserved_slots=0, reserved_risk="0")) as solo:
                        solo.initialize()
                        orders = solo.terminal.snapshot()["orders"]
                        if not full_entry(data, orders):
                            answer = "unknown", "受限计划单独演练未完整挂出，无法证明额度竞争"
                            break
                        trace[0].setdefault("solo_counts", {})[ident] = len(orders)
        except CapabilityError as e:
            answer = "unknown", e.code + " · " + e.message
        except (ValueError, KeyError, IndexError, ArithmeticError) as e:
            answer = "unknown", "联合证据不完整 · " + type(e).__name__
        results.append(dict(case(code, *answer, public_trace(trace)), title=title))
    return summarize(results)


def full_entry(data, orders):
    from .expectations import split_matches

    spec = data["spec"]
    intent = spec["steps"][0]["intent"]
    return all(
        o["status"] == "pending" and o["symbol"] == intent["symbol"] for o in orders
    ) and split_matches(
        orders, Decimal(intent["lots"]), spec["entry_policy"]["parts"], data["contract"]
    )


def exercise(run, markets, members, code, trace, *, gap=False):
    from ..domain import Calendar, scheduled_open
    from ..trading import bridge, service
    from .example import ACCOUNT
    from .faults import deliver, dispatch

    cap = min(Decimal(member["spec"]["max_account_risk_usd"]) for member in members)
    risk, unknown, orders = audit(run, run.pump(), trace, "初始核对")
    if risk > cap or unknown or any(not o["plan_id"] for o in orders):
        return "failed", "总风险超限、未决或存在无归属票据"
    if not orders:
        return "not_triggered", "未产生可核对的挂单或持仓"
    pending = {o["ticket"]: o["plan_id"] for o in orders if o["status"] == "pending"}
    participants = set(pending.values())
    # All instruments receive their clock event before any scheduler tick.
    for _ in range(60):
        run.tape.advance(run.tape.at + 60000)
        for symbol, market in markets.items():
            if scheduled_open(st.instant(run.tape.at), Calendar.NY17, gold=symbol == "XAUUSD"):
                run.tape.quote(symbol, market["quote"]["bid"], market["quote"]["ask"])
    lost = None
    if code == "L05":
        frame = dispatch(run)
        if not frame:
            return "not_triggered", "没有待派发的改价请求"
        lost = run.terminal.execute(frame)
        deliver(
            run,
            dict(
                command_id=frame["command_id"],
                state="unknown",
                evidence={"reason": "transport_interrupted"},
            ),
        )
        with run.factory.begin() as db:
            if bridge.dispatch(db, service.account(db, ACCOUNT), 1):
                return "failed", "未决期间仍有新派发"
        audit(run, [], trace, "回执未知")
    else:
        actions = run.pump()
        risk, unknown, orders = audit(run, actions, trace, "同时换柱")
        if risk > cap or unknown or any(not o["plan_id"] for o in orders):
            return "failed", "换柱后风险超额或归属不完整"
    run.tape.advance(run.tape.at + 1000)
    triggered = False
    ladders = {}
    for symbol, market in markets.items():
        group = [o for o in orders if o["symbol"] == symbol and o["status"] == "pending"]
        if not group:
            continue
        types = {
            m["spec"]["steps"][0]["intent"]["order_type"]
            for m in members
            if m["contract"]["symbol"] == symbol
        }
        if len(types) != 1:
            return "unknown", "同品种反向挂单无法在同一报价中验证"
        buy = next(iter(types)).startswith("buy")
        quote = market["quote"]
        spread = Decimal(quote["ask"]) - Decimal(quote["bid"])
        targets = sorted({Decimal(o["open_price"]) for o in group}, reverse=not buy)
        if gap:
            from .expectations import projection

            # Stress the intended new level even when one order had to remain
            # on an older price due to the account budget.
            for item in members:
                if item["contract"]["symbol"] != symbol:
                    continue
                frame = item["source"]["timeframe"]
                line = item["spec"]["steps"][0]["condition"]["signal"]
                proof = projection(
                    line,
                    run.tape.closed(symbol, frame, run.tape.at),
                    Decimal(item["contract"]["tick_size"]),
                )
                targets.append(Decimal(proof["price"]))
            targets.sort(reverse=not buy)
        ladders[symbol] = [
            (price - spread if buy else price, spread)
            for price in (targets[-1:] if gap else targets)
        ]
        triggered = True
    while any(ladders.values()):
        for symbol, levels in ladders.items():
            if levels:
                bid, spread = levels.pop(0)
                run.tape.quote(symbol, str(bid), str(bid + spread))
        if any(ladders.values()):
            interim = run.pump()
            occupied, _, _ = audit(run, interim, trace, "逐档触价")
            if occupied > cap or any(a["action"] == "open" for a in interim):
                return "failed", "逐档成交后超额或重复挂单"
            run.tape.advance(run.tape.at + 1000)
    if lost:
        actions = run.pump()
        if actions:
            return "failed", "未知回执期间发生重复派发"
        audit(run, actions, trace, "未决时触价")
        deliver(run, lost)
    actions = run.pump()
    risk, unknown, final = audit(run, actions, trace, "恢复核对" if lost else "同时触价")
    if unknown or any(a["action"] == "open" for a in actions):
        return "failed", "恢复后指令仍未决或出现重复挂单"
    if risk > cap:
        return "failed", f"成交后合计风险 {risk} USD 超过上限 {cap} USD，请核实跳价与成交偏差"
    if not triggered:
        return "not_triggered", "没有适用触价票据"
    with run.factory.begin() as db:
        grants = dict(
            db.query(m.Position.ticket, m.Assignment.plan_id)
            .join(m.Assignment, m.Assignment.position_id == m.Position.id)
            .filter(m.Assignment.ended_at.is_(None))
            .all()
        )
    held = [o for o in final if o["status"] == "position"]
    if not held:
        return "not_triggered", "没有持仓可核实"
    if any(
        not o["plan_id"] or grants.get(o["ticket"]) != o["plan_id"] or Decimal(o["sl"]) <= 0
        for o in held
    ):
        return "failed", "持仓归属或保护不符"
    if code == "L05":
        if len({o["plan_id"] for o in held}) < 2:
            return "unknown", "缺少第二计划的持仓保护证据"
        return "passed", "未决时暂停新派发，原回执恢复后逐票核实保护"
    if len(participants) < 2:
        return "not_triggered", "起点不足两份计划同时在挂，未证明额度竞争"
    missing = set(trace[0]["plans"]) - participants
    if len(trace[0]["plans"]) != len(members) or missing != set(trace[0]["risk_blocks"]):
        return (
            "unknown",
            f"{len(members)} 份计划中仅 {len(participants)} 份有起始挂单，缺其余计划竞争或阻断证据",
        )
    fills = {o["ticket"]: o["plan_id"] for o in held if o["ticket"] in pending}
    for ident in participants:
        batch = [o for o in trace[0]["orders"] if o["plan_id"] == ident]
        if not full_entry(run.member_inputs[ident], batch):
            return "unknown", "起始挂单数量、品种或手数未完整匹配批准配置"
    if missing:
        with run.factory.begin() as db:
            if db.query(m.Command).filter(m.Command.plan_id.in_(missing)).first():
                return "unknown", "初始受限计划出现后续指令，需核对额度变化"
    if fills != pending or len(held) != len(pending):
        return "unknown", "起始挂单未全部形成可核对的原计划持仓"
    return (
        "passed",
        f"{len(members)} 份计划共用账户，{len(participants)} 份挂单，"
        f"{len(missing)} 份因风险额度受限未派发，逐票归属核实，风险 {risk} USD",
    )


def fixture():
    from .example import validation_fixture

    members = []
    for i in range(5):
        data = validation_fixture()
        spec = data["spec"]
        spec["title"] = f"Joint {i}"
        spec["max_account_risk_usd"] = "25"
        for step in spec["steps"]:
            step["intent"]["max_loss_usd"] = "10"
            if i >= 3:
                step["intent"]["symbol"] = "USDCAD"
        if i >= 3:
            data["contract"]["symbol"] = "USDCAD"
            spec["steps"][0]["condition"]["signal"].update(
                composite_id="chart2", revision_id="rev2"
            )
        members.append(data)
    return dict(members=members)
