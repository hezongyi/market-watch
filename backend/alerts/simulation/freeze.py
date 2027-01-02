"""Bounded read side. Never serialize a broker identity, user credential or approval."""

from decimal import Decimal

from sqlalchemy import select

from .. import storage as st
from ..capabilities.context import CapabilityError
from ..config import settings
from ..domain import Calendar, scheduled_open
from ..trading import managed_exit, workflow
from ..trading import models as m
from ..trading import schemas as s
from ..trading.domain import ACTIVE, blockers, digest, fail


def identify(db, acct, q):
    if q.draft_spec:
        return None, q.draft_spec
    row = db.get(m.Plan, q.plan_id)
    if not row or row.account_id != acct.id:
        fail("NOT_FOUND", "计划不可用")
    if q.version not in {row.version, row.approved_version} or not q.version:
        fail("VERSION_CONFLICT", "计划版本已变化，请刷新")
    rev = db.get(m.Revision, (row.id, q.version))
    return row, s.PlanSpec.model_validate(rev.spec)


def stamp(acct):
    return dict(
        generation=acct.generation,
        sequence=acct.sequence,
        captured_at=acct.snapshot.get("captured_at"),
    )


def compatible(db, acct, snapshot):
    from ..trading.validation_stamp import validation_guard

    previous = snapshot.model_dump(exclude={"guard"})
    current = stamp(acct)
    if not snapshot.guard:
        return previous == current
    if previous != current and not (
        snapshot.generation == acct.generation
        and snapshot.sequence < acct.sequence
        and current["captured_at"] is not None
        and 0 <= current["captured_at"] - snapshot.captured_at <= 30000
    ):
        return False
    return snapshot.guard == validation_guard(db, acct)


def inspect(db, acct, row, spec, at):
    snap = acct.snapshot
    blockers_now = list(blockers(acct, at))
    symbol = spec.steps[0].intent.symbol if spec.steps else None
    quote = snap.get("quotes", {}).get(symbol)
    market = (
        scheduled_open(st.instant(at), Calendar.NY17, gold=symbol == "XAUUSD")
        if symbol in {"EURUSD", "USDCAD", "XAUUSD"}
        else None
    )
    if not quote or not 0 <= at - quote["observed_at"] <= 15000:
        blockers_now.append("QUOTE_STALE")
    from ..trading.session_exceptions import market_health

    state = market_health(db, acct, at).get("states", {}).get(symbol, {})
    rule = next((r for r in snap.get("instruments", []) if r["symbol"] == symbol), None)
    if symbol in snap.get("broker_halts", {}) or state.get("phase") == "closed":
        market = False
    if snap.get("reconcile_next_snapshot"):
        blockers_now.append("DEPENDENCY_PENDING")
    if snap.get("protection_conflicts"):
        blockers_now.append("PROTECTION_CHANGED")
    if (
        not rule
        or not rule.get("trade_allowed")
        or rule.get("version") != spec.steps[0].intent.rule_version
    ):
        blockers_now.append("INSTRUMENT_CHANGED")
    if market is False:
        blockers_now.append("MARKET_CLOSED")
    if not acct.enabled:
        blockers_now.append("ACCOUNT_DISABLED")
    from .. import runtime_health
    from ..trading.market_compute import covers

    roles = ["trading_management"]
    if symbol and covers(settings.oms_compute_pairs, acct.id, symbol):
        roles.append("oms_compute")
    workers = runtime_health.summary(db, roles, at=at)
    management = workers[0]
    progress = management.get("watermark") or {}
    last = (progress.get("last_ok") or {}).get(acct.id)
    if management.get("state") in ("stale", "missing") or (
        row
        and row.approved_version
        and (
            acct.id not in progress.get("healthy", [])
            or not last
            or not 0 <= at - last <= runtime_health.STALE_MS
        )
    ):
        blockers_now.append("MANAGEMENT_STALE")
    if len(workers) > 1 and workers[1].get("state") not in ("idle", "running", "ok"):
        blockers_now.append("COMPUTE_STALE")
    current = {}
    if row and row.approved_version:
        plan = workflow.read(db, acct, only=row.id)
        if plan:
            w = plan[0]["workflow"]
            current = {
                k: w.get(k)
                for k in (
                    "phase",
                    "group",
                    "watch_verified_at",
                    "last_evaluated_at",
                    "watch_reliable",
                    "positions",
                    "pending",
                    "minute_backlog",
                    "interruption",
                    "touch_update",
                )
            }
            update = w.get("touch_update") or {}
            if update.get("overdue_since") and market is True:
                blockers_now.append("ROLL_OVERDUE")
            if w.get("pending") and not update.get("last_confirmed_at"):
                blockers_now.append("PENDING_UNVERIFIED")
            if w.get("minute_backlog"):
                blockers_now.append("MINUTE_BACKLOG")
            orders = w.get("watch_orders") or []
            current["protected"] = sum(Decimal(o.get("sl") or "0") > 0 for o in orders)
            current["tickets"] = len(orders)
            current["take_profit"] = sum(Decimal(o.get("tp") or "0") > 0 for o in orders)
            if current["protected"] < len(orders):
                blockers_now.append("STOP_MISSING")
            if not w.get("watch_reliable") or w.get("interruption"):
                blockers_now.append("WATCH_UNVERIFIED")
    if row and row.approved_version and not current:
        blockers_now.append("WATCH_UNVERIFIED")
    if db.scalar(
        select(m.Command.id)
        .where(m.Command.account_id == acct.id, m.Command.state.in_(ACTIVE))
        .limit(1)
    ):
        blockers_now.append("COMMAND_PENDING")
    return dict(
        checked_at=at,
        stamp=stamp(acct),
        symbol=symbol,
        quote_at=quote and quote["observed_at"],
        direction=spec.steps[0].intent.order_type if spec.steps else None,
        timeframe=spec.steps[0].condition.signal.timeframe
        if spec.steps and spec.steps[0].condition and spec.steps[0].condition.signal
        else None,
        inspected_at=last,
        workers=[{k: w.get(k) for k in ("role", "checked_at", "state")} for w in workers],
        market_open=market,
        blockers=sorted(set(blockers_now)),
        workflow=current,
    )


def freeze(db, acct, q, *, at=None, namespace="", ownership=None):
    at = st.now_ms() if at is None else at
    row, spec = identify(db, acct, q)
    if q.origin == "current":
        if (
            not row
            or q.version != row.approved_version
            or not q.snapshot
            or not compatible(db, acct, q.snapshot)
        ):
            fail("VERSION_CONFLICT", "当前快照或生效版本已变化，请刷新")
    check = inspect(db, acct, row, spec, at)
    data = dict(
        check=check,
        origin=q.origin,
        version=q.version,
        plan_id=q.plan_id,
        digest=digest(spec.model_dump(mode="json")),
        at=at,
        missing=[],
    )
    if q.mode == "check":
        return data
    missing = data["missing"]
    snap = acct.snapshot
    if not spec.steps:
        missing.append("计划没有可验证的规则")
        return data
    step = spec.steps[0]
    symbol = step.intent.symbol
    contract = next((r for r in snap.get("instruments", []) if r["symbol"] == symbol), None)
    from .verdict import exclusions

    data["excluded"] = exclusions(
        spec.model_dump(mode="json"),
        contract,
        check["workflow"] if q.origin == "current" else None,
        bool(q.candidate_version),
    )
    if not spec.touch:
        missing.append(
            "当前版本仅管理持仓，未绑定原入场趋势线，无法模拟后续规则"
            if spec.positions
            else "旧版入场或分层退出规则暂不支持快速模拟"
        )
        return data
    if not step.condition or not step.condition.signal:
        missing.append("需要已绑定的触价趋势线计划")
        return data
    signal = step.condition.signal
    quote = snap.get("quotes", {}).get(symbol)
    if not contract or not quote or not snap.get("complete"):
        missing.append("缺少完整合约、双边报价或账户快照")
        return data
    if (
        acct.identity["currency"] != "USD"
        or symbol not in ("EURUSD", "USDCAD", "XAUUSD")
        or signal.calendar != "ny17"
    ):
        missing.append("当前合约或交易日历尚无可核实的模拟模型")
    if not signal.trend_pending_v1 or len(signal.points) != 2:
        missing.append("缺少两个锚点或滚动策略")
        return data
    if not all(
        acct.id in accounts
        for accounts in (
            settings.oms_watch_accounts,
            settings.oms_touch_accounts,
            settings.oms_trend_pending_accounts,
        )
    ):
        missing.append("账户未开启触价值守能力")
    if "COMMAND_PENDING" in check["blockers"]:
        missing.append("账户存在未决指令，需先核对")
    quick = q.mode == "quick" and ownership is None and not namespace
    own = set()
    if q.origin == "current":
        from .current import capture

        if not check["workflow"].get("watch_reliable") or "STOP_MISSING" in check["blockers"]:
            missing.append("当前票据或保护证据不完整")
        else:
            own = capture(db, acct, row, data, namespace=namespace, quick=quick)
            if ownership is not None and own:
                if ownership.intersection(own):
                    missing.append("同一券商票据被重复认领")
                ownership.update(own)
            if q.candidate_version and not missing:
                from .candidate import capture_candidate

                capture_candidate(db, row, q.candidate_version, data)

    if missing:
        return data
    from ..trading.group_risk import exposure
    from ..trading.ticket_terms import reserved_slots

    try:
        total, selected_risk = exposure(acct, own, at)
        data["reserved_risk"] = str(total - selected_risk)
        data["reserved_slots"] = (
            len(snap["orders"]) - len(own) + reserved_slots(db, acct, row.id if row else None)
        )
    except CapabilityError:
        missing.append("其他订单的风险或容量无法确认")
        return data
    from ..mt4_continuation import sources
    from ..trading.service import capture_sources, check_terminal

    selected = sources(db, acct, ready=False).get(symbol) or capture_sources(
        db, {symbol}, calendars=("ny17",)
    ).get(symbol)
    revision = db.get(st.CompositeRevision, signal.revision_id)
    if (
        not selected
        or not revision
        or any(
            selected.get(k) != getattr(signal, k)
            for k in ("composite_id", "revision_id", "calendar")
        )
        or signal.mapping_id not in (None, revision.mapping_id)
        or signal.history_version_id not in (None, revision.history_version_id)
    ):
        missing.append("当前账户行情来源或版本不匹配")
        return data
    try:
        check_terminal(db, acct, revision, symbol)
        from ..trading.entry_signal import watch_history
        from .closed_market import intervals, snapshot_window, stable, window

        if spec.touch and watch_history(db, acct, symbol, signal):
            check["watch_history"] = True
        data["breaks"] = intervals(db, acct, symbol, at)
        orders = data.get("current", {}).get("orders", [])
        exits_only = quick and bool(orders) and all(o["status"] == "position" for o in orders)
        bars = (
            []
            if exits_only
            else managed_exit.candles_covering(db, signal, symbol, at, signal.points[0].start)
        )
        stale = at - quote["observed_at"] > 15000
        if exits_only:
            data["closed_interval"] = snapshot_window(
                db, signal, bars, quote, check, at, data["breaks"], exits_only=True
            )
        elif quick and stale:
            # Preserve verified dealer hours when available. A failed check may
            # annotate the gap, so only copy its diagnostics on success.
            verified = check.copy()
            try:
                data["closed_interval"] = window(db, acct, signal, bars, quote, verified, at)
            except CapabilityError:
                data["closed_interval"] = snapshot_window(
                    db, signal, bars, quote, check, at, data["breaks"]
                )
            else:
                check.update(verified)
        else:
            data["closed_interval"] = window(db, acct, signal, bars, quote, check, at)
        if (
            (check.get("simulated_open") or (check.get("snapshot_simulation") and stale))
            and q.origin == "current"
            and not stable(db, acct, row, data, quote["observed_at"])
        ):
            missing.append("最后报价与当前订单、管理或回执时间不一致")
            return data
    except CapabilityError as exc:
        # Only expose fixed public reasons. Provider failures can include private identifiers.
        known = {
            "等待最新收盘 K 线确认",
            "报价与最后确认柱不连续",
            "缺少休市前可核实的双边报价",
            "无法确认下个模拟交易时段",
            "报价时间与检查时刻冲突",
            "当前双边报价已过期",
            "趋势线区间缺少交易柱",
            "趋势线区间有冲突或未确认的交易柱",
            "等待确认行情准备完成",
            "趋势线起点已不在确认行情中",
            "画线锚点价格与确认行情不一致",
            "画线锚点必须对应已确认 K 线",
        }
        reason = exc.message if exc.message in known else "锚点或已确认参考柱不可用"
        missing.append(f"{symbol} {signal.timeframe} · {reason}")
        return data
    except ValueError:
        missing.append("锚点或已确认参考柱不可用")
        return data
    if (not bars and not exits_only) or len(bars) > 3000:
        missing.append("参考柱为空或超出演练容量")
        return data
    data["bars"] = [
        {
            k: b[k]
            for k in (
                "start",
                "end",
                "open",
                "high",
                "low",
                "close",
                "complete",
                "observed_minutes",
                "source_confirmed",
                "time_closed",
            )
            if k in b
        }
        for b in bars
    ]
    data["spec"] = spec.model_dump(mode="json", exclude_unset=True)
    data["spec"].pop("idea", None)
    data["spec"]["title"] = "Validation"
    s.PlanSpec.model_validate(data["spec"])
    if spec.entry_draft_v1:
        missing.append("草稿尚未配置完整")
    data["source"] = {
        k: getattr(signal, k) for k in ("composite_id", "revision_id", "timeframe", "calendar")
    }
    data["contract"] = s.Instrument.model_validate(contract).model_dump(mode="json")
    data["quote"] = {k: quote[k] for k in ("bid", "ask", "observed_at")}
    data["terms"] = (
        settings.oms_ticket_terms[acct.id].model_dump(mode="json")
        if acct.id in settings.oms_ticket_terms
        else {}
    )
    data["account"] = {
        k: snap[k]
        for k in (
            "balance",
            "equity",
            "free_margin",
            "pending_gtc_v1",
            "file_pending_gtc_v1",
            "ticket_identity_v1",
            "file_ticket_identity_v1",
            "pending_fill_identity_v1",
            "trading_allowed",
            "broker_credit",
            "closed_net",
            "pending_expiry_v1",
            "split_pending_expiry_v1",
            "pending_expiry_receipt_v1",
        )
        if k in snap
    }
    return data
