"""One compact fact per evaluated close, plus material wait transitions."""

from ..config import settings
from .domain import digest
from .service import event


def record(db, acct, plan, step, source, at, close, deadline, result, facts, *, notice=None):
    if not settings.oms_compute_pairs or not getattr(acct, "id", None):
        return
    if (
        acct.identity["environment"] != "demo"
        or f"{acct.id}:{step.intent.symbol}" not in settings.oms_compute_pairs
    ):
        return
    direction = getattr(source, "direction", None)
    if direction is None and getattr(step.condition, "capture", None):
        direction = "above" if step.intent.order_type.startswith("buy") else "below"
    key = digest([plan.id, plan.approved_version, step.id, close, result])
    event(
        db,
        acct,
        notice or "market_close_checked",
        dict(
            version=plan.approved_version,
            step_id=step.id,
            symbol=step.intent.symbol,
            timeframe=source.timeframe,
            revision_id=source.revision_id,
            history_version_id=source.history_version_id,
            mapping_id=source.mapping_id,
            calendar=source.calendar,
            points=[p.model_dump(mode="json") for p in getattr(source, "points", []) or []],
            close_at=close,
            checked_at=at,
            deadline=deadline,
            outcome=result,
            evidence={**facts, "direction": direction},
        ),
        plan_id=plan.id,
        key="market:" + key,
        occurred_at=at,
    )


def close_result(db, acct, plan, step, source, at, deadline, sample, level, signal, **extra):
    if not settings.oms_compute_pairs:
        return
    bar = sample["bar"]
    data = {
        k: sample.get(k)
        for k in ("atr", "run_id", "algorithm", "input_revision", "history_revision")
    }
    data.update(
        {k: bar.get(k) for k in ("start", "open", "high", "low", "close", "observed_minutes")}
    )
    data.update(threshold=str(level), **extra)
    outcome = "missed" if signal and at >= deadline else "hit" if signal else "no_cross"
    record(db, acct, plan, step, source, at, bar["end"], deadline, outcome, data)
