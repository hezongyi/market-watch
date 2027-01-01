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


QUICK = {k: SCENARIOS[k] for k in ("Q01", "Q02", "Q03", "Q04", "Q05", "Q06", "Q07")}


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


def exclusions(spec, contract, workflow=None, candidate=False):
    from decimal import Decimal

    result = {}
    steps = spec["steps"]
    entry = steps[0]["intent"]
    if workflow and workflow.get("watch_reliable"):
        if workflow.get("pending") or workflow.get("positions"):
            result["Q01"] = "首挂已在起点之前完成"
        if workflow.get("positions"):
            result.update(dict.fromkeys(("Q02", "Q03", "Q07"), "首次成交已发生"))
    if not candidate:
        if not any(s["intent"].get("sl_policy") == "entry_break_even_v1" for s in steps):
            result["Q05"] = "未设置保本"
        if not (workflow or {}).get("take_profit") and not any(
            Decimal(s["intent"].get("tp") or 0) for s in steps
        ):
            result["Q06"] = "未设置止盈"
    if (spec.get("entry_policy") or {}).get("parts") == 1 or (
        contract and entry.get("lots") and Decimal(entry["lots"]) < 2 * Decimal(contract["lot_min"])
    ):
        result["Q07"] = "单票不适用"
    return result


def missing_report(directory, frozen):
    excluded = frozen.get("excluded", {})
    reason = "；".join(frozen["missing"])
    return summarize(
        [
            dict(
                case(k, "excluded", excluded[k]) if k in excluded else case(k, "unknown", reason),
                title=v,
            )
            for k, v in directory.items()
        ]
    )
