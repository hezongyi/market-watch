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
