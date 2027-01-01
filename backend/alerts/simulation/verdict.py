"""Business results are separate from execution status and applicability."""

from collections import Counter

PRIORITY = ("failed", "unknown", "not_triggered", "passed")
SCENARIOS = {
    "Q01": "首挂数量、拆分与保护",
    "Q02": "换柱滚动",
    "Q03": "双边报价触价",
    "Q04": "固定止损",
    "Q05": "逐票保本与回撤",
    "Q06": "止盈",
    "Q07": "部分成交后余挂",
    "Q08": "长期管理",
    "F01": "短时断线恢复",
}


def summarize(cases):
    counts = Counter(row["outcome"] for row in cases)
    if not set(counts) <= set(PRIORITY) | {"excluded"}:
        raise ValueError("Unknown outcome")
    return dict(
        verdict=next((s for s in PRIORITY if counts[s]), "empty"),
        counts={s: counts[s] for s in PRIORITY},
        applicable=len(cases) - counts["excluded"],
        excluded=counts["excluded"],
        cases=cases,
    )


def case(code, outcome, reason, evidence=None):
    return dict(
        code=code,
        title=SCENARIOS.get(code, code),
        outcome=outcome,
        reason=reason,
        evidence=evidence or [],
    )


def public_trace(frames):
    """A report cannot expose a usable command, raw receipt or broker identifier."""
    tickets = {}

    def alias(key):
        return tickets.setdefault(key, f"sim-{len(tickets) + 1:02d}") if key else None

    for frame in frames:
        for order in frame["orders"]:
            order["ticket"] = alias(order["ticket"])
        for receipt in frame.get("receipts", []):
            receipt["ticket"] = alias(receipt["ticket"])
        actions = []
        for payload in frame["actions"]:
            item = {
                k: payload[k]
                for k in ("action", "symbol", "lots", "price", "sl", "tp")
                if k in payload
            }
            if payload.get("ticket"):
                item["ticket"] = alias(payload["ticket"])
            actions.append(item)
        frame["actions"] = actions
    return frames
