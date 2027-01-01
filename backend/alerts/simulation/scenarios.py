"""Run independent paths on a bounded, frozen input. All state changes go via OMS or the dealer."""

from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .. import storage as st
from ..capabilities.context import CapabilityError
from ..composite_series import period
from ..config import TicketTerms, settings
from ..domain import Calendar, scheduled_open
from ..trading import models as m
from ..trading import schemas as s
from .example import ACCOUNT, seed, start
from .expectations import projection, split_matches
from .market import IDENTITY, Tape
from .runtime import Runtime
from .terminal import VirtualTerminal
from .verdict import SCENARIOS, case, summarize


class Scenario(Runtime):
    def __init__(self, data):
        self.data = data
        self.symbol = data["contract"]["symbol"]
        self.frame = data["source"]["timeframe"]
        self.spec = deepcopy(data["spec"])
        self.entry = self.spec["steps"][0]["intent"]
        self.buy = self.entry["order_type"].startswith("buy")
        self.tick = Decimal(data["contract"]["tick_size"])
        self.sign = 1 if self.buy else -1
        self.trace = []
        self.tape = Tape(data["at"])
        for _ in range(4321):
            if scheduled_open(
                st.instant(self.tape.at), Calendar.NY17, gold=self.symbol == "XAUUSD"
            ):
                break
            self.tape.advance(self.tape.at + 60000)
        self.tape._closed[self.symbol, self.frame] = data["bars"].copy()
        self.tape.quote(self.symbol, data["quote"]["bid"], data["quote"]["ask"])
        snap = s.Snapshot(
            **data["account"],
            identity=IDENTITY,
            sequence=1,
            captured_at=self.tape.at,
            broker_clock=self.tape.at // 1000,
            ea_online=True,
            broker_online=True,
            instruments=[data["contract"]],
            quotes=self.tape.quotes,
            orders=data.get("current", {}).get("orders", []),
            history=data.get("current", {}).get("history", []),
            cash_operations=[],
            history_from=None,
            complete=True,
            history_truncated=True,
        ).model_dump()
        self.terminal = VirtualTerminal(self.tape, snap)
        self.engine = create_engine("sqlite://")
        self.factory = sessionmaker(
            self.engine, expire_on_commit=False, info={"simulation_feed": self.tape}
        )

    def initialize(self):
        st.bootstrap(self.engine)
        with self.factory.begin() as db:
            signal = self.spec["steps"][0]["condition"]["signal"]
            signal.update(mapping_id="map", history_version_id="past")
            seed(
                db,
                self.terminal.snapshot(),
                self.data["bars"][0]["start"],
                symbol=self.symbol,
                composite=signal["composite_id"],
                revision=signal["revision_id"],
                at=self.tape.at,
            )
            if self.data.get("current"):
                from .current import restore

                db.get(m.Account, ACCOUNT).sequence = self.data["current"]["sequence"]
                restore(db, self.data["current"], self.spec)
            else:
                start(db, self.spec)
        self.record()

    def record(self, *, disconnected=False):
        if disconnected:
            from ..trading import management, service
            from .example import heartbeat

            with self.factory.begin() as db:
                heartbeat(db)
                management.tick(db, service.account(db, ACCOUNT))
            actions = []
        else:
            actions = self.pump()
        book = self.terminal.snapshot()
        with self.factory.begin() as db:
            state = db.query(m.Plan).one().state
            events = db.query(m.Event).count()
        self.trace.append(
            dict(
                at=self.tape.at,
                quote=self.tape.quotes[self.symbol],
                actions=actions,
                bridge="disconnected" if disconnected else "online",
                state=state,
                events=events,
                orders=[
                    {
                        k: o.get(k)
                        for k in (
                            "gtc",
                            "ticket",
                            "status",
                            "open_price",
                            "close_price",
                            "lots",
                            "sl",
                            "tp",
                        )
                    }
                    for o in book["orders"] + book["history"]
                ],
            )
        )
        return actions

    def move(self, price, *, entry=False, delay=1000):
        q = self.tape.quotes[self.symbol]
        spread = Decimal(q["ask"]) - Decimal(q["bid"])
        bid = price - (spread if self.buy == entry else 0)
        self.tape.advance(self.tape.at + delay)
        self.tape.quote(self.symbol, str(bid), str(bid + spread))
        return self.record()

    def bar(self):
        end = period(self.tape.at, self.frame, "ny17")[1]
        q = self.tape.quotes[self.symbol]
        while self.tape.at < end:
            self.tape.advance(min(end, (self.tape.at // 60000 + 1) * 60000))
            if scheduled_open(
                st.instant(self.tape.at), Calendar.NY17, gold=self.symbol == "XAUUSD"
            ):
                self.tape.quote(self.symbol, q["bid"], q["ask"])
        return self.record()


@contextmanager
def scenario(data):
    if settings.database_url != "sqlite://":
        raise RuntimeError("Sandbox required")
    settings.oms_watch_accounts = settings.oms_touch_accounts = (
        settings.oms_trend_pending_accounts
    ) = frozenset({ACCOUNT})
    settings.oms_ticket_terms = {ACCOUNT: TicketTerms.model_validate(data["terms"])}
    run = Scenario(data)
    clock = st._simulation_clock.set(run.tape)
    local = st._local_session.set(run.factory)
    try:
        yield run
    finally:
        st._local_session.reset(local)
        st._simulation_clock.reset(clock)
        run.engine.dispose()
        run.terminal.close()


def reconnect(run, result):
    from ..trading import workflow
    from ..trading.domain import ACTIVE

    before = run.trace[-1]
    q = before["quote"]
    for _ in range(3):
        run.tape.advance(run.tape.at + 10000)
        run.record(disconnected=True)
        with run.factory.begin() as db:
            if (
                db.query(m.Command).filter(m.Command.state.in_(ACTIVE)).count()
                or run.trace[-1]["state"] != "active"
            ):
                return result("failed", "失联时出现待发指令或提前停止")
    run.tape.quote(run.symbol, q["bid"], q["ask"])
    actions = run.record()
    with run.factory.begin() as db:
        w = workflow.read(db, db.get(m.Account, ACCOUNT))[0]["workflow"]
    if (
        any(a["action"] == "open" for a in actions)
        or run.trace[-1]["state"] != "active"
        or w.get("interruption")
        or w.get("group") == "processing"
    ):
        return result("failed", "恢复后重复下单、丢失值守或仍待处理")
    if not w.get("watch_reliable"):
        return result("unknown", "恢复后尚无可靠值守证据")
    return result("passed", "断桥 30 秒后恢复快照，原计划继续值守")


def exercise(run, code):
    run.initialize()

    def result(outcome, reason):
        return case(code, outcome, reason, run.trace)

    orders = run.trace[-1]["orders"]
    entry = run.entry
    if not orders:
        return result("unknown", "未形成券商挂单，需核对距离、风险和来源")
    if run.data.get("current"):
        orders = [o for o in orders if o["status"] in ("pending", "position")]
        if code == "Q01":
            return result("excluded", "首挂已在起点之前完成")
        held = [o for o in orders if o["status"] == "position"]
        if held:
            if code in ("Q02", "Q03", "Q07"):
                return result("excluded", "首次成交已发生")
            if len(orders) != len(held):
                return result("unknown", "余挂与持仓并存，需核实后续顺序")
            return exit_branch(run, code, result, held)
    if any(o["status"] != "pending" or Decimal(o["sl"]) != Decimal(entry["sl"]) for o in orders):
        return result("failed", "初始保护或订单状态与计划不符")
    lots = Decimal(entry["lots"])
    rule = run.data["contract"]
    count = len(orders)
    if not split_matches(orders, lots, run.spec["entry_policy"]["parts"], rule):
        return result("failed", "分票手数与批准配置不符")
    if code == "Q01":
        if any(
            not o["gtc"] or Decimal(o["tp"] or 0) != Decimal(entry.get("tp") or 0) for o in orders
        ):
            return result("failed", "券商挂单有效期或止盈不符")
        return result("passed", "分票、总量、持续有效及逐票保护一致")
    if code == "Q02":
        source = run.spec["steps"][0]["condition"]["signal"]
        if source.get("multiplier"):
            return result("unknown", "缺少独立确认的 ATR 偏移序列")
        for _ in range(2):
            prior = {o["ticket"]: Decimal(o["open_price"]) for o in run.trace[-1]["orders"]}
            actions = run.bar()
            target = projection(
                source, run.tape.closed(run.symbol, run.frame, run.tape.at), run.tick
            )
            run.trace[-1]["target"] = target
            expected = Decimal(target["price"])
            active = run.trace[-1]["orders"]
            if any(a["action"] != "modify" for a in actions):
                return result("failed", "换柱出现意外撤单或新开单，需核对风控")
            if {o["ticket"] for o in active} != set(prior) or any(
                o["status"] != "pending" or Decimal(o["open_price"]) != expected for o in active
            ):
                return result("failed", "券商在挂价或原票据与换柱目标不符")
            if sorted(a["ticket"] for a in actions) != sorted(
                k for k, v in prior.items() if v != expected
            ):
                return result("failed", "漏改或重复改价")
        return result("passed", "两次换柱逐票核对，目标不变时不重复改价")
    if code == "F01":
        return reconnect(run, result)
    first = Decimal(orders[0]["open_price"])
    run.move(first - run.sign * run.tick, entry=True)
    if any(o["status"] != "pending" for o in run.trace[-1]["orders"]):
        return result("failed", "触价前一跳提前成交")
    if code in ("Q07", "Q05"):
        run.terminal.fill_limit = 1
    run.move(first, entry=True)
    if code == "Q05":
        for n in range(1, count):
            run.terminal.fill_limit = 1
            run.move(first + run.sign * run.tick * 2 * n, entry=True)
    filled = [o for o in run.trace[-1]["orders"] if o["status"] == "position"]
    if len(filled) != (1 if code == "Q07" else count):
        return result("failed", "触价后的持仓数量不符")
    if code == "Q03":
        return result("passed", "前一跳未成交，触价时成交")
    if code == "Q07":
        run.bar()
        pending = [o for o in run.trace[-1]["orders"] if o["status"] == "pending"]
        if len(pending) != count - 1 or any(Decimal(o["open_price"]) != first for o in pending):
            return result("failed", "首票成交后余挂变化")
        protect = next((s for s in run.spec["steps"] if s["module"] == "protection"), None)
        if protect:
            run.move(Decimal(protect["condition"]["threshold"]))
            first_order = next(
                o for o in run.trace[-1]["orders"] if o["ticket"] == filled[0]["ticket"]
            )
            if first_order["status"] != "position" or Decimal(first_order["sl"]) != first:
                return result("failed", "首票未独立保本")
        run.terminal.fill_limit = 1
        quote = run.tape.quotes[run.symbol]
        run.move(Decimal(quote["ask" if run.buy else "bid"]) + run.sign * run.tick, entry=True)
        book = run.trace[-1]["orders"]
        late = [o for o in book if o["status"] == "position" and o["ticket"] != filled[0]["ticket"]]
        if len(late) != 1 or Decimal(late[0]["sl"]) == first:
            return result("failed", "迟到票未独立接管或继承了首票止损")
        if [o for o in book if o["status"] == "pending"] != [
            o for o in pending if o["ticket"] != late[0]["ticket"]
        ] or any(a["action"] == "open" for t in run.trace[1:] for a in t["actions"]):
            return result("failed", "余挂发生变化或发出补单")
        return result("passed", "迟到票独立成交，未补单，余挂不变")
    return exit_branch(run, code, result, filled)


def exit_branch(run, code, result, filled):
    if code == "F01":
        return reconnect(run, result)
    if code == "Q08":
        initial = run.tape.at
        q = run.tape.quotes[run.symbol]
        for day in range(1, 22):
            at = initial + day * 86400000
            run.tape.advance(at)
            if scheduled_open(st.instant(at), Calendar.NY17, gold=run.symbol == "XAUUSD"):
                run.tape.quote(run.symbol, q["bid"], q["ask"])
            run.record()
            if run.trace[-1]["state"] != "active" or not run.terminal.snapshot()["orders"]:
                return result("failed", "持仓期间计划提前退出")
        return result("passed", "跨三周逐日检查，持仓仍在值守")
    if code == "Q05":
        protect = next(step for step in run.spec["steps"] if step["module"] == "protection")
        trigger = Decimal(protect["condition"]["threshold"])
        run.move(trigger)
        if run.move(trigger):
            return result("failed", "重复报价再次发出保护指令")
        before = {o["ticket"]: o for o in filled}
        for o in run.trace[-1]["orders"]:
            original = before.get(o["ticket"])
            if not original:
                continue
            goal = max(Decimal(original[k]) * run.sign for k in ("open_price", "sl")) * run.sign
            if o["status"] != "position" or Decimal(o["sl"]) != goal or o["tp"] != original["tp"]:
                return result("failed", "未按各自成交价保本、放宽止损或更改止盈")
        filled = [o for o in run.trace[-1]["orders"] if o["ticket"] in before]
    key = "tp" if code == "Q06" else "sl"
    prices = {o["ticket"]: Decimal(o[key] or 0) for o in filled}
    if not prices or not all(prices.values()):
        return result("unknown", "票据缺少对应退出价格")
    for price in sorted(set(prices.values()), reverse=run.buy != (key == "tp")):
        run.move(price)
    end = run.trace[-1]
    actual = {
        o["ticket"]: Decimal(o["close_price"])
        for o in end["orders"]
        if o["ticket"] in prices and o["status"] == "closed"
    }
    if end["state"] != "completed" or actual != prices:
        return result("failed", "退出价格或全部平仓核对不符")
    return result("passed", "逐票退出，系统核对平仓后结束")


def quick(data):
    cases = []
    for code in SCENARIOS:
        if data.get("missing"):
            cases.append(case(code, "unknown", "；".join(data["missing"])))
            continue
        spec = data["spec"]
        entry = spec["steps"][0]["intent"]
        if code == "Q05" and not any(s["module"] == "protection" for s in spec["steps"]):
            cases.append(case(code, "excluded", "未设置保本"))
        elif code == "Q06" and not Decimal(entry.get("tp") or 0):
            cases.append(case(code, "excluded", "未设置止盈"))
        elif code == "Q07" and (
            spec["entry_policy"]["parts"] == 1
            or Decimal(entry["lots"]) < 2 * Decimal(data["contract"]["lot_min"])
        ):
            cases.append(case(code, "excluded", "单票不适用"))
        else:
            try:
                with scenario(data) as run:
                    cases.append(exercise(run, code))
            except CapabilityError as e:
                cases.append(case(code, "unknown", e.code + " · " + e.message))
            except (ValueError, KeyError, ArithmeticError) as e:
                cases.append(case(code, "unknown", "输入或执行证据不足 · " + type(e).__name__))
    return summarize(cases)
