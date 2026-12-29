"""Report broker evidence separately from authorisation to use it."""

from ..config import settings
from .domain import FRESH_MS, blockers, fail

IDENTITY = ("ticket_identity_v1", "file_ticket_identity_v1", "pending_fill_identity_v1")


def missing(snapshot, kind):
    expiry = "pending_expiry_v1" if kind == "sell_stop" else "split_pending_expiry_v1"
    return [
        key for key in (*IDENTITY, expiry, "pending_expiry_receipt_v1") if not snapshot.get(key)
    ]


def admission(acct):
    return (
        acct.id in settings.oms_trend_pending_accounts
        and acct.snapshot.get("gateway_workflow") == 11
        and acct.sequence > 0
    )


def require_admission(acct, step):
    if not admission(acct):
        fail("CLIENT_UPDATE_REQUIRED", "此账户尚未开放滚动挂单或网关版本待核实")
    if step.intent.symbol not in {"EURUSD", "XAUUSD", "USDCAD"}:
        fail("INSTRUMENT_CHANGED", "该品种尚未开放趋势线滚动挂单")
    if acct.sequence and missing(acct.snapshot, step.intent.order_type):
        fail("PENDING_EXPIRY_UNVERIFIED", "请先对齐终端挂单与票据核验能力")


def require_current(acct, kind, at):
    if not acct.sequence or blockers(acct, at) or acct.snapshot.get("reconcile_next_snapshot"):
        fail("NOT_READY", "等待本次连接的完整账户快照与执行许可")
    if missing(acct.snapshot, kind):
        fail("PENDING_EXPIRY_UNVERIFIED", "等待当前终端核实票据身份、成交归属与原生到期")


def report(acct, at):
    from .workflow_actions import WORKFLOW_FORMAT

    snap = acct.snapshot
    current = bool(
        acct.sequence
        and 0 <= at - snap.get("captured_at", 0) <= FRESH_MS
        and snap.get("complete")
        and not snap.get("errors")
        and not snap.get("reconcile_next_snapshot")
    )
    return dict(
        ea_build=snap.get("ea_build"),
        agent_build=snap.get("agent_build"),
        gateway=snap.get("gateway_workflow"),
        admitted=admission(acct),
        format=WORKFLOW_FORMAT,
        required=11,
        generation=acct.generation,
        current=current,
        captured_at=snap.get("captured_at"),
        blockers=blockers(acct, at),
        missing={
            kind: missing(snap, kind) if current else ["CURRENT_SNAPSHOT_REQUIRED"]
            for kind in ("buy_stop", "sell_stop", "buy_limit", "sell_limit")
        },
        symbols={
            r["symbol"]: dict(
                trade_allowed=bool(current and r.get("trade_allowed")),
                tape=bool(current and snap.get("opening_agent_v2") and tape.get("ticks")),
                bounded_market=bool(
                    current
                    and snap.get("trend_guard_v1")
                    and snap.get("opening_agent_v2")
                    and tape.get("bounded_market")
                ),
            )
            for r in snap.get("instruments", [])
            for tape in [snap.get("opening_tapes", {}).get(r["symbol"], {})]
        },
    )
