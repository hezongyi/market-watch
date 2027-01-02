"""Immutable approved input. Missing legacy evidence differs from a signed empty list."""

from dataclasses import dataclass

HISTORY_CHANGED = "历史缺口已变化，请重新审阅趋势线"
HISTORY_MISSING = "缺少审批时的历史缺口记录，请核对原计划"


@dataclass(frozen=True, slots=True)
class ApprovedHistory:
    intervals: tuple[tuple[int, int], ...] | None

    @classmethod
    def read(cls, preparation):
        if "history_gaps" not in preparation:
            return cls(None)
        gaps = preparation["history_gaps"]
        if not isinstance(gaps, list) or len(gaps) > 8:
            raise ValueError("Invalid approval history")
        copied = []
        for pair in gaps:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or any(type(t) is not int for t in pair)
            ):
                raise ValueError("Invalid history interval")
            left, right = pair
            started = preparation.get("started_at")
            if (
                type(started) is not int
                or not 0 < left < right <= started
                or right - left > 74 * 3600000
                or (copied and left < copied[-1][1])
            ):
                raise ValueError("Invalid history interval bounds")
            copied.append((left, right))
        return cls(tuple(copied))

    @property
    def bound(self):
        return self.intervals is not None

    def fields(self):
        if not self.bound:
            return {}
        return {"history_gaps": [list(pair) for pair in self.intervals]}

    def issue(self, observed, *, required=False):
        if not self.bound:
            return HISTORY_MISSING if required else None
        if self.fields()["history_gaps"] != observed:
            return HISTORY_CHANGED
        return None


def entry_snapshot(data, rows):
    """Keep broker IDs in the order layer. An unsent replacement still has an original."""
    from .plan_engine import EntrySnapshot, Part

    return EntrySnapshot(
        parts=tuple(
            Part(
                status=status,
                lots=order.get("lots"),
                price=order.get("open_price"),
                sl=order.get("sl"),
                tp=order.get("tp"),
                filled=bool(order.get("filled_lots")),
                replacing=status == "unsent" and bool(order.get("ticket")),
            )
            for status, order, _ in rows
        ),
        allocation=tuple(part["lots"] for part in data["parts"]),
        triggered=bool(data.get("triggered")),
        resizing=bool(data.get("resizing")),
    )
