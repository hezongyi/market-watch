"""Decisions for one signed entry group, in logical part order. No broker identities or IO."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal


@dataclass(frozen=True, slots=True)
class Part:
    status: str
    lots: str | None = None
    price: str | None = None
    sl: str | None = None
    tp: str | None = None
    filled: bool = False
    replacing: bool = False


@dataclass(frozen=True, slots=True)
class Target:
    amounts: tuple[str, ...]
    price: str
    sl: str
    tp: str


@dataclass(frozen=True, slots=True)
class EntrySnapshot:
    parts: tuple[Part, ...]
    allocation: tuple[str, ...]
    triggered: bool
    resizing: bool

    @property
    def has_fill(self):
        return self.triggered or any(
            p.filled or p.status in {"position", "closed"} for p in self.parts
        )


@dataclass(frozen=True, slots=True)
class Decision:
    action: Literal[
        "manage", "verify_flat", "wait", "block", "price", "replace", "open", "modify", "hold"
    ]
    index: int | None = None
    reason: str | None = None


def evaluate(snapshot: EntrySnapshot, target: Target | None = None) -> Decision:
    """Request pricing only for eligible entries. Emit at most one intent per pass."""
    parts = snapshot.parts
    if snapshot.has_fill:
        if parts and all(p.status in {"closed", "cancelled", "unsent", "rejected"} for p in parts):
            return Decision("verify_flat")
        return Decision("manage")
    if any(p.status in {"unknown", "cancelled"} for p in parts):
        return Decision("block", reason="RECONCILIATION_REQUIRED")
    if any(p.status == "active" for p in parts):
        return Decision("wait", reason="DEPENDENCY_PENDING")
    pending = [p for p in parts if p.status == "pending"]
    if snapshot.resizing and pending and any(p.replacing for p in parts):
        return Decision("replace")
    if target is None:
        return Decision("price")
    if pending and (
        snapshot.allocation != target.amounts
        or any(
            Decimal(p.sl) != Decimal(target.sl) or Decimal(p.tp) != Decimal(target.tp)
            for p in pending
        )
    ):
        return Decision("replace")
    for index, lots in enumerate(target.amounts):
        if index >= len(parts) or parts[index].status in {"unsent", "rejected"}:
            return Decision("open", index)
        part = parts[index]
        if part.status != "pending" or Decimal(part.lots) != Decimal(lots):
            return Decision("block", index, "TICKET_CONFLICT")
        if Decimal(part.price) != Decimal(target.price):
            return Decision("modify", index)
    return Decision("hold")


def reached(above: bool, value: Decimal, threshold: Decimal) -> bool:
    return value >= threshold if above else value <= threshold


def improves_stop(buy: bool, current: Decimal, target: Decimal) -> bool:
    return current <= 0 or (target > current if buy else target < current)


def verified_flat(holdings: tuple[tuple[str, Decimal, bool], ...]) -> bool:
    return bool(holdings) and all(
        status == "closed" and remaining == 0 and not visible
        for status, remaining, visible in holdings
    )


def assigned_steps(spec, pid):
    positions = spec.get("positions") or {}
    return [
        step
        for step in spec["steps"]
        if not positions or (pid and positions.get(step["intent"].get("position_step")) == pid)
    ]


@dataclass(frozen=True, slots=True)
class Level:
    above: bool
    threshold: Decimal
    side: str
    entry: Decimal | None = None
    signed_risk: Decimal | None = None

    def observed(self, quote: Decimal) -> Decimal:
        return (quote - self.entry) / self.signed_risk if self.signed_risk else quote

    def trigger(self):
        if self.signed_risk:
            return self.above == (
                self.signed_risk > 0
            ), self.entry + self.threshold * self.signed_risk
        return self.above, self.threshold


def level(order, kind, source, threshold):
    buy = order["order_type"].startswith("buy")
    args = kind == "at_or_above", Decimal(threshold), "bid" if buy else "ask"
    if source != "mt4_r_v1":
        return Level(*args)
    stop = order.get("risk_sl", order["sl"])
    if stop is None:
        raise ValueError("未指定初始止损")
    entry = Decimal(order["open_price"])
    distance = entry - Decimal(stop)
    if not distance or (distance > 0) != buy:
        raise ValueError("无法确定初始风险距离")
    return Level(*args, entry, distance)


def protection_levels(spec, scope, pid, anchor):
    """A scoped grant never changes the terms for a late fill or an unfilled sibling."""
    if scope and pid and pid in (scope.get("positions") or {}).values():
        spec = scope
    for step in assigned_steps(spec, pid):
        if step["intent"].get("sl_policy") != "entry_break_even_v1":
            continue
        c = step["condition"]
        if c["kind"] in {"at_or_above", "at_or_below"}:
            yield level(anchor, c["kind"], c["source"], c["threshold"]).trigger()


def closed_bar_hit(kind, value, threshold):
    return {
        "close_above": value >= threshold,
        "close_below": value <= threshold,
        "line_above": value > threshold,
        "line_below": value < threshold,
    }[kind]
