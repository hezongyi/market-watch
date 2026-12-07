"""Bind an approved exit to immutable two-anchor chart alert geometry."""

from sqlalchemy import select

from ..storage import ChartAlert, ChartAlertVersion, SignalRow
from .domain import fail


def check_binding(db, step):
    binding = step.condition.drawing
    alert = db.get(ChartAlert, binding.alert_id)
    version = db.scalar(select(ChartAlertVersion).where(ChartAlertVersion.alert_id == binding.alert_id,
                                                        ChartAlertVersion.version == binding.version))
    if not alert or not version or alert.status != "active" or alert.version != binding.version:
        fail("DRAWING_BINDING_CHANGED", "选择正在运行的画线告警版本")
    config = version.config
    condition = config["condition"]
    line = (condition.get("right") or {}).get("line") or {}
    if (config["mode"] != binding.mode or condition["relation"] not in {"cross", "cross_up", "cross_down"} or
            condition["left"]["kind"] != "price" or len(line.get("points", [])) != 2 or
            (config.get("association") or {}).get("object_kind") != "drawing" or
            version.market_identity.get("symbol", "").replace("/", "").replace("_", "") != step.intent.symbol):
        fail("DRAWING_BINDING_CHANGED", "画线告警需要匹配品种、双锚点及批准的触发口径")
    return version


def observed_cross(db, binding, since, at):
    # Query immutable event facts, including events committed while the worker was offline.
    # Never act on a late, stale or pre-entry signal.
    signal = db.scalar(select(SignalRow).where(SignalRow.chart_alert_id == binding.alert_id,
        SignalRow.occurred_at > since, SignalRow.occurred_at >= at - 15_000, SignalRow.occurred_at <= at,
        SignalRow.evidence["rule_version"].as_integer() == binding.version
    ).order_by(SignalRow.occurred_at, SignalRow.id).limit(1))
    if signal:
        return {"source": "chart_alert_v1", "event_id": signal.id, "observed_at": signal.occurred_at,
                "drawing": binding.model_dump(), "direction": signal.direction,
                "price": signal.evidence["price"], "threshold": signal.evidence["threshold"]}
