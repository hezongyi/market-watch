"""Report broker evidence separately from authorisation to use it."""

from decimal import Decimal

from ..config import settings
from .domain import FRESH_MS, blockers, fail

KINDS = ("buy_stop", "sell_stop", "buy_limit", "sell_limit")
IDENTITY = ("ticket_identity_v1", "file_ticket_identity_v1", "pending_fill_identity_v1")


def ticket_identity(snapshot):
    return all(snapshot.get(key) for key in IDENTITY)


def missing(snapshot, kind, *, gtc=False):
    if gtc:
        return [
            key
            for key in (*IDENTITY, "pending_gtc_v1", "file_pending_gtc_v1")
            if snapshot.get(key) is not True
        ]
    expiry = "pending_expiry_v1" if kind == "sell_stop" else "split_pending_expiry_v1"
    return [
        key for key in (*IDENTITY, expiry, "pending_expiry_receipt_v1") if not snapshot.get(key)
    ]


def admission(acct):
    return (
        acct.id in settings.oms_trend_pending_accounts
        and acct.snapshot.get("gateway_workflow") in (11, 12, 13, 14)
        and acct.sequence > 0
    )


def bounded(snap, symbol):
    tape = snap.get("opening_tapes", {}).get(symbol) or {}
    return bool(
        snap.get("trend_guard_v1")
        and snap.get("opening_agent_v2")
        and tape.get("bounded_market")
        and tape.get("ticks")
    )


def require_admission(acct, step, *, executing=False, gtc=False):
    if not admission(acct):
        fail("CLIENT_UPDATE_REQUIRED", "此账户尚未开放滚动挂单或网关版本待核实")
    if step.intent.symbol not in {"EURUSD", "XAUUSD", "USDCAD"}:
        fail("INSTRUMENT_CHANGED", "该品种尚未开放趋势线滚动挂单")
    if gtc:
        from .touch import enabled, require_gtc

        if not enabled(acct):
            fail("TOUCH_UNAVAILABLE", "当前账户尚未开放新版触价入场")
        require_gtc(acct)
        if step.condition.signal.trend_pending_v1.missed != "wait":
            fail("TOUCH_ONLY", "长期挂单仅支持等待重新满足条件")
        return
    if not executing and step.condition.signal.trend_pending_v1.missed == "chase":
        from ..storage import now_ms

        status = report(acct, now_ms())
        if not status["symbols"].get(step.intent.symbol, {}).get("can_chase"):
            fail(
                "PENDING_EXPIRY_UNVERIFIED",
                "有限追入需要当前品种的有界市价能力与连续报价，请改选等待或结束",
            )
    if acct.sequence and missing(acct.snapshot, step.intent.order_type):
        fail("PENDING_EXPIRY_UNVERIFIED", "请先对齐终端挂单与票据核验能力")


def require_current(acct, kind, at, *, gtc=False):
    if not acct.sequence or blockers(acct, at) or acct.snapshot.get("reconcile_next_snapshot"):
        fail("NOT_READY", "等待本次连接的完整账户快照与执行许可")
    if gtc:
        from .touch import require_gtc

        require_gtc(acct)
    elif missing(acct.snapshot, kind):
        fail("PENDING_EXPIRY_UNVERIFIED", "等待当前终端核实票据身份、成交归属与原生到期")


def report(acct, at, sources=None):
    from .touch import enabled
    from .workflow_actions import WORKFLOW_FORMAT

    snap = acct.snapshot
    current = bool(
        acct.sequence
        and 0 <= at - snap.get("captured_at", 0) <= FRESH_MS
        and snap.get("complete")
        and not snap.get("errors")
        and not snap.get("reconcile_next_snapshot")
    )

    gtc_missing = missing(snap, None, gtc=True) if current else ["CURRENT_SNAPSHOT_REQUIRED"]
    gtc_reason = (
        "当前账户尚未开放长期挂单"
        if not enabled(acct)
        else "等待本次连接的完整账户快照"
        if not current
        else "等待支持长期挂单的交易网关"
        if snap.get("gateway_workflow") not in (12, 13, 14) or WORKFLOW_FORMAT < 12
        else "请核对 MT4 终端和桥接的长期挂单及票据能力"
        if gtc_missing
        else None
    )

    def capabilities(rule):
        symbol = rule["symbol"]
        allowed = bool(current and rule.get("trade_allowed"))
        tape = snap.get("opening_tapes", {}).get(symbol) or {}
        supported = symbol in {"EURUSD", "XAUUSD", "USDCAD"}
        available = (
            supported and admission(acct) and current and (sources is None or symbol in sources)
        )
        permitted = allowed and not blockers(acct, at)
        kinds = [kind for kind in KINDS if available and not missing(snap, kind)]
        quote = snap.get("quotes", {}).get(symbol) or {}
        priced = bool(quote and 0 <= at - quote["observed_at"] <= FRESH_MS)
        chase = bool(
            permitted
            and priced
            and bounded(snap, symbol)
            and tape.get("tradable")
            and tape["tradable"][-1]
            and tape.get("since")
            and tape["since"] <= tape["ticks"][-1][0]
            and all(
                Decimal(tape["ticks"][-1][i]) == Decimal(quote[k])
                for i, k in ((1, "bid"), (2, "ask"))
            )
            and tape["ticks"][-1][0] <= snap["captured_at"]
            and any(k.endswith("_stop") for k in kinds)
            and 0 <= at - tape["ticks"][-1][0] <= FRESH_MS
        )
        return dict(
            # Fixed and capture GTC entries do not require trend admission.
            gtc=dict(
                kinds=list(KINDS) if not gtc_reason else [],
                can_submit=bool(not gtc_reason and permitted and priced),
                rolling=bool(not gtc_reason and available),
                rolling_reason=(
                    gtc_reason
                    or (
                        "品种尚未开放趋势线滚动挂单"
                        if not supported
                        else "请核对趋势线账户准入和行情源"
                        if not available
                        else None
                    )
                ),
                reason=gtc_reason
                or ("等待交易许可或报价恢复" if not permitted or not priced else None),
            ),
            trade_allowed=allowed,
            tape=bool(current and snap.get("opening_agent_v2") and tape.get("ticks")),
            bounded_market=current and bounded(snap, symbol),
            supported=supported,
            kinds=kinds,
            can_chase=chase,
            can_submit=bool(permitted and kinds and priced),
            can_reconcile=current,
            stops=["fixed", "candle"]
            if sources is None or acct.identity["environment"] == "demo"
            else ["fixed"],
            frames=(
                (["M1"] if sources is not None and acct.identity["environment"] == "demo" else [])
                + ["H1", "H4", "D1"]
            )
            if available
            else [],
            can_cancel=bool(permitted and ticket_identity(snap)),
            can_protect=bool(permitted and ticket_identity(snap)),
            reason=(
                "品种尚未开放"
                if not supported
                else "核对当前连接、行情与账户准入"
                if not available
                else "核对终端原生到期与票据能力"
                if not kinds
                else "等待交易许可或报价恢复"
                if not permitted or not priced
                else None
            ),
            chase_reason=None if chase else "等待当前品种有界市价能力、有效报价及交易许可",
        )

    return dict(
        ea_build=snap.get("ea_build"),
        agent_build=snap.get("agent_build"),
        gateway=snap.get("gateway_workflow"),
        admitted=admission(acct),
        gtc=dict(required=12, admitted=enabled(acct), missing=gtc_missing, reason=gtc_reason),
        format=WORKFLOW_FORMAT,
        required=11,
        generation=acct.generation,
        current=current,
        captured_at=snap.get("captured_at"),
        blockers=blockers(acct, at),
        missing={
            kind: missing(snap, kind) if current else ["CURRENT_SNAPSHOT_REQUIRED"]
            for kind in KINDS
        },
        symbols={r["symbol"]: capabilities(r) for r in snap.get("instruments", [])},
    )
