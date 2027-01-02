"""Faults at clock, dealer, transport and receipt boundaries only."""

from decimal import Decimal

from ..trading import bridge, management, service
from ..trading import models as m
from ..trading import schemas as s
from ..trading.domain import ACTIVE
from .example import ACCOUNT, HOUR, heartbeat, sync
from .verdict import case

FAULTS = {
    "F02": "桥接长期中断",
    "F03": "派发前后重启",
    "F04": "改价与成交交错",
    "F05": "分票执行中断",
    "F06": "快照先到与迟到回执",
    "F07": "行情停更与恢复",
    "F08": "保本部分拒绝",
    "F09": "跨季度值守",
    "F10": "平仓后仍有余挂",
    "F11": "离线期间成交",
    "F12": "候选保护范围变化",
    "L06": "券商端人工变更",
    "L07": "跳空与滑点",
}


def event(run, label):
    run.trace[-1]["fault"] = label


def settled(run):
    with run.factory.begin() as db:
        return not db.query(m.Command).filter(m.Command.state.in_(ACTIVE)).count()


def dispatch(run):
    with run.factory.begin() as db:
        heartbeat(db)
        sync(db, run.terminal)
        management.tick(db, service.account(db, ACCOUNT))
    with run.factory.begin() as db:
        return bridge.dispatch(db, service.account(db, ACCOUNT), 1)


def deliver(run, receipt):
    with run.factory.begin() as db:
        acct = service.account(db, ACCOUNT)
        bridge.receipt(db, acct, 1, s.Receipt.model_validate(receipt))
        sync(db, run.terminal)


def delayed(run, code, result, first):
    run.bar(pump=False)
    frame = dispatch(run)
    if not frame or frame["payload"]["action"] != "modify":
        return result("not_triggered", "换柱未产生改价请求")
    ident = frame["command_id"]
    if code == "F04":
        run.move(first, entry=True, disconnected=True)
        event(run, "收到改价请求前已成交")
        deliver(run, dict(command_id=ident, state="rejected", evidence={"code": "TICKET_CHANGED"}))
        run.record()
        if any(o["status"] != "position" for o in run.trace[-1]["orders"]) or not settled(run):
            return result("failed", "改价冲突后原票未核实")
        with run.factory.begin() as db:
            if db.query(m.Position).filter_by(status="open").count() != len(run.trace[0]["orders"]):
                return result("failed", "未接管全部抢先成交票")
        return result("passed", "改价被拒后接管原票")
    receipt = run.terminal.execute(frame)
    run.record(disconnected=True)
    event(run, "券商已受理，指令回执延迟")
    with run.factory.begin() as db:
        acct = service.account(db, ACCOUNT)
        sync(db, run.terminal)
        if bridge.dispatch(db, acct, 1):
            return result("failed", "未核对即再次派发")
    for _ in range(2):
        deliver(run, receipt)
    actions = run.record()
    event(run, "重复回执已核对")
    with run.factory.begin() as db:
        cmd = db.get(m.Command, ident)
        count = db.query(m.Event).filter_by(command_id=ident, kind="bridge_receipt").count()
        if cmd.state != "succeeded" or count != 1:
            return result("failed", "迟到回执未按原指令去重")
    if not settled(run) or any(a.get("ticket") == frame["payload"]["ticket"] for a in actions):
        return result("failed", "出现重复改价或未决指令")
    return result("passed", "先同步快照，迟到及重复回执仅计一次")


def exercise_fault(run, code):
    def result(outcome, reason):
        return dict(case(code, outcome, reason, run.trace), title=FAULTS[code])

    orders = [o for o in run.trace[0]["orders"] if o["status"] in ("position", "pending")]
    if not orders:
        return result("unknown", "缺少在挂或持仓起点")
    pending = all(o["status"] == "pending" for o in orders)
    first = Decimal(orders[0]["open_price"])
    q = run.tape.quotes[run.symbol]
    if code == "F12":
        return stale_candidate(run, result)
    if code == "F03":
        restart(run)
        if pending:
            run.bar(pump=False)
            frame = dispatch(run)
            if not frame:
                return result("not_triggered", "重启后没有待派发动作")
            run.terminal.execute(frame)
            restart(run)
            prior = run.terminal.query(frame["command_id"])
            if not prior:
                return result("failed", "重启后券商回执丢失")
            deliver(run, prior)
            if any(a.get("ticket") == frame["payload"].get("ticket") for a in run.record()):
                return result("failed", "重启后重复下单")
            event(run, "重启后通过原指令查询券商结果")
        restart(run)
        if run.record() or not settled(run) or run.trace[-1]["state"] != "active":
            return result("failed", "重启后重复执行或有未决")
        return result("passed", "重读双账本后无重复动作")
    if code == "F08":
        return protection_failure(run, result, orders, first, pending)
    if code == "F09":
        if pending:
            run.move(first, entry=True)
        initial = run.tape.at
        quote = run.tape.quotes[run.symbol]
        for day in [*range(7, 91, 7), 90, 91]:
            run.tape.advance(initial + day * 24 * HOUR)
            if day == 49:
                restart(run)
            from ..domain import Calendar, scheduled_open
            from ..storage import instant

            if scheduled_open(instant(run.tape.at), Calendar.NY17, gold=run.symbol == "XAUUSD"):
                run.tape.quote(run.symbol, quote["bid"], quote["ask"])
            if (
                run.record()
                or run.trace[-1]["state"] != "active"
                or not run.terminal.snapshot()["orders"]
            ):
                return result("failed", f"第 {day} 天出现额外动作或停止")
        return result("passed", "跨周并重启，持仓第 91 天仍在管理")
    if code == "L06":
        if pending:
            run.move(first, entry=True)
        current = [o for o in run.trace[-1]["orders"] if o["status"] == "position"]
        if not current:
            return result("unknown", "缺少已核实持仓")
        manual_close(run, current[0])
        actions = run.record()
        event(run, "券商侧手动平掉一票")
        active = [o for o in run.trace[-1]["orders"] if o["status"] == "position"]
        if len(active) != len(current) - 1 or any(
            a["action"] in ("open", "close") for a in actions
        ):
            return result("failed", "人工平仓后重复开平或余量不符")
        return result("passed", "手动平仓后核对剩余票据，无补开")
    if code == "F07":
        run.tape.advance(run.tape.at + 60000)
        actions = run.record()
        event(run, "桥接仍在线，报价停止 60 秒")
        if actions or run.trace[-1]["quote"]["observed_at"] != q["observed_at"]:
            return result("failed", "过期报价被刷新或产生新操作")
        run.move(Decimal(q["bid"]), entry=not run.buy)
        event(run, "恢复双边报价")
        if run.trace[-1]["state"] != "active" or not settled(run):
            return result("failed", "行情恢复后仍未正常值守")
        return result("passed", "新快照未伪造新报价，恢复后继续值守")
    if code in ("F02", "F04", "F06", "F10", "F11") and not pending:
        return result("excluded", "当前起点已成交")
    if code in ("F04", "F06"):
        return delayed(run, code, result, first)
    if code == "F02":
        if run.frame != "H1":
            return result("excluded", "本项以小时线检查跨柱恢复")
        for _ in range(6):
            run.bar(pump=False)
            run.record(disconnected=True)
            event(run, "桥接中断，券商继续保留原挂单")
        if run.tape.at - run.trace[0]["at"] < 6 * HOUR:
            run.tape.advance(run.trace[0]["at"] + 6 * HOUR)
            run.tape.quote(run.symbol, q["bid"], q["ask"])
        actions = run.record()
        event(run, "恢复并核对最新目标")
        final = run.trace[-1]
        changed = [a.get("ticket") for a in actions]
        if (
            any(a["action"] != "modify" for a in actions)
            or len(changed) != len(set(changed))
            or final["state"] != "active"
            or {o["ticket"] for o in orders} != {o["ticket"] for o in final["orders"]}
        ):
            return result("failed", "恢复后重复改价、替换票据或停止值守")
        if not changed:
            return result("not_triggered", "未观察到恢复改价")
        return result("passed", "断线六小时，原票恢复后每票最多改价一次")
    if code == "F10":
        if len(orders) < 2:
            return result("excluded", "单票没有余挂")
        run.terminal.fill_limit = 1
        run.move(first, entry=True)
        run.move(Decimal(orders[0]["sl"]))
        event(run, "已成交票平仓，余挂仍在")
        final = run.trace[-1]
        if (
            final["state"] != "active"
            or len([o for o in final["orders"] if o["status"] == "pending"]) != len(orders) - 1
        ):
            return result("failed", "尚有余挂时结束或余挂变化")
        return result("passed", "余挂未核清，计划继续值守")
    if code == "F11":
        run.move(first, entry=True, disconnected=True)
        event(run, "离线成交")
        run.move(Decimal(orders[0]["sl"]), disconnected=True)
        event(run, "离线触发券商止损")
        run.record()
        event(run, "重连核对历史")
        if run.trace[-1]["state"] != "completed" or not settled(run):
            return result("failed", "未从已平历史确认成交与平仓")
        return result("passed", "离线成交并止损，恢复后核清历史")
    if code == "L07":
        if pending:
            run.move(first, entry=True)
        gap = Decimal(orders[0]["sl"]) - run.sign * run.tick * 5
        run.move(gap)
        event(run, "跳过止损五个最小价位")
        if run.trace[-1]["state"] != "completed" or any(
            o["status"] != "closed" or Decimal(o["close_price"]) != gap
            for o in run.trace[-1]["orders"]
        ):
            return result("failed", "退出价格未体现跳空或仍未核清")
        return result("passed", "按越过止损后的首个可成交报价退出")
    return result("unknown", "尚无完整故障轨迹")


def restart(run):
    import sqlite3

    with run.engine.connect() as conn:
        state = conn.connection.driver_connection.serialize()
    dealer = run.terminal.db.serialize()
    run.engine.dispose()
    run.terminal.db.close()
    run.terminal.db = sqlite3.connect(":memory:")
    run.terminal.db.deserialize(dealer)
    with run.engine.connect() as conn:
        conn.connection.driver_connection.deserialize(state)


def interrupt_opening(run):
    from .example import step

    if run.data.get("current") or run.spec["entry_policy"]["parts"] == 1:
        return case("F05", "excluded", "仅在启动时分票适用")
    run.engine.dispose()
    run.initialize(pump=False)
    step(run.factory, run.terminal)
    orders = run.terminal.snapshot()["orders"]
    if len(orders) != 1:
        return case("F05", "not_triggered", "未能单独形成首挂")
    run.terminal.fill_limit = 1
    run.move(Decimal(orders[0]["open_price"]), entry=True)
    event(run, "首票成交时余份尚未发送")
    final = run.trace[-1]
    if (
        len(final["orders"]) != 1
        or final["orders"][0]["status"] != "position"
        or final["state"] != "active"
        or not settled(run)
        or any(a["action"] == "open" for a in final["actions"])
    ):
        return case("F05", "failed", "首票成交后继续下单或未接管", run.trace)
    return case("F05", "passed", "首票成交后未发送剩余份额", run.trace)


def manual_close(run, order):
    from ..trading.domain import digest
    from .market import IDENTITY

    payload = dict(action="close", symbol=run.symbol, ticket=order["ticket"], lots=order["lots"])
    run.terminal.execute(
        dict(
            command_id="external-close",
            identity=IDENTITY,
            intent_hash=digest(payload),
            payload=payload,
            expires_at=run.tape.at + 10000,
        )
    )


def protection_failure(run, result, orders, first, pending):
    if len(orders) < 2:
        return result("excluded", "仅一票，不适用第二票拒绝")
    protect = next(
        (
            s
            for s in run.data.get("candidate", run.spec)["steps"]
            if s["intent"].get("sl_policy") == "entry_break_even_v1"
        ),
        None,
    )
    if not protect:
        return result("excluded", "没有保本规则")
    if pending:
        run.move(first, entry=True)
    run.move(Decimal(protect["condition"]["threshold"]), disconnected=True)
    for i in range(2):
        frame = dispatch(run)
        if not frame or frame["payload"]["action"] != "modify":
            return result("not_triggered", "没有触发两票保本")
        if i == 0:
            deliver(run, run.terminal.execute(frame))
        else:
            refused = frame["payload"]["ticket"]
            deliver(
                run,
                dict(
                    command_id=frame["command_id"],
                    state="rejected",
                    evidence={"code": "BROKER_REFUSED"},
                ),
            )
    run.record()
    event(run, "第二票保护被券商明确拒绝")
    final = run.trace[-1]
    if any(a.get("ticket") == refused for a in final["actions"]):
        return result("failed", "被拒指令再次发出")
    for o in final["orders"]:
        if o["status"] == "position" and (Decimal(o["sl"]) == Decimal(o["open_price"])) == (
            o["ticket"] == refused
        ):
            return result("failed", "拒绝票或其他票的保护与预期不符")
    return result("passed", "被拒票保留原保护，其他票已各自保本")


def stale_candidate(run, result):
    from ..capabilities.context import CapabilityError
    from ..trading import service
    from .candidate import preview_candidate
    from .example import ACCOUNT

    if not run.data.get("candidate"):
        return result("excluded", "仅在候选保护审阅时适用")
    initial = next((o for o in run.trace[0]["orders"] if o["status"] == "position"), None)
    if not initial:
        return result("unknown", "没有可核对的候选持仓")
    try:
        with run.factory.begin() as db:
            original = preview_candidate(db, run.data)
    except CapabilityError as e:
        return result("unknown", "初始候选无法审阅 · " + e.code)
    manual_close(run, initial)
    run.record()
    event(run, "审阅后外部平仓，保护范围变化")
    try:
        with run.factory.begin() as db:
            service.apply_plan(db, service.account(db, ACCOUNT), original)
    except CapabilityError as e:
        if e.code not in {"REVIEW_CHANGED", "POSITION_CHANGED", "MANAGEMENT_CONFLICT"}:
            return result("unknown", "未证明原审阅范围失效 · " + e.code)
        return result("passed", "过时候选未生效 · " + e.code)
    return result("failed", "过时的保护范围仍被批准")
