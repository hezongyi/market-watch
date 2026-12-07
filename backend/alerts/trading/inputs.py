"""Read existing self-built live/indicator facts; never substitute execution quotes."""

from decimal import Decimal

from ..storage import CompositeRevision, HistoryVersion, MarketComposite
from .conditions import atr_threshold
from .domain import fail


def composite_sample(db, binding, previous, *, at):
    from ..composite_chart import chart_page
    from ..composite_quotes import live_snapshot, sampled_observation
    from ..composite_series import period
    from ..fixed_indicators import outputs, request
    from ..observed_indicators import OBSERVED
    from ..price_alert_evaluator import eligibility

    revision = db.get(CompositeRevision, binding.revision_id)
    composite = db.get(MarketComposite, binding.composite_id)
    if (not revision or not composite or revision.composite_id != composite.id or
            composite.permission_scope != "workspace:default" or
            revision.rules["aggregation_calendar"] != binding.calendar):
        fail("SOURCE_BINDING_CHANGED", "Approved self-built revision/calendar unavailable")
    # Same ownership, session, authentication and realtime gates as price rules.
    eligibility(db, revision, mode="intrabar", now=at, lock=False)
    live = live_snapshot(db, revision, now=at)
    sample = sampled_observation(live)
    if (not sample or not live.get("confirmed_tail_ready") or
            live.get("market_session") != "scheduled_open" or live.get("calendar_verified") is not True or
            not 0 <= at - sample["observed_at"] <= 15_000):
        fail("ANALYSIS_INPUT_PENDING", "Self-built price/confirmation/session is not ready")
    h4_start, h4_end = period(at, "H4", binding.calendar)
    frozen = (previous or {}).get("frozen_atr")
    if not frozen or frozen["h4_start"] != h4_start:
        page = chart_page(db, composite.id, "H4", before=h4_start, count=1, revision_id=revision.id, now=at)
        bars = page["bars"]
        if not bars or bars[-1]["end"] > h4_start or not bars[-1].get("source_confirmed"):
            fail("ANALYSIS_INPUT_PENDING", "Last closed self-built H4 is not confirmed")
        # Full-origin shared Wilder ATR14, using actual valid bars. Sparse M1
        # coverage is distinct from failed confirmation and does not reset ATR.
        run = request(db, page, {"name": "ATR", "params": {"period": 14}}, stamp=h4_start,
                      input_policy=OBSERVED)
        values = outputs(db, run, bars[-1]["start"], h4_start) if run.status == "complete" else []
        if not values or not values[-1].get("initialized"):
            fail("ANALYSIS_INPUT_PENDING", "Shared H4 ATR14 is warming up in the data worker")
        atr = Decimal(str(values[-1]["values"]["value"]))
        if not atr.is_finite() or atr <= 0:
            fail("ANALYSIS_INPUT_PENDING", "H4 ATR is unavailable")
        frozen = {"h4_start": h4_start, "h4_end": h4_end, "atr": str(atr), "run_id": run.id,
                  "closed_bar_start": values[-1]["start"], "input_revision": page["input_revision"],
                  "algorithm": run.algorithm, "history_version_id": revision.history_version_id,
                  "history_checksum": db.get(HistoryVersion, revision.history_version_id).manifest["checksum"]}
    threshold = atr_threshold(binding.boundary, frozen["atr"], binding.direction)
    evidence = {"source": "composite_atr03_h4_v1", "source_id": composite.id, "revision": revision.id,
                "price": str(sample["value"]), "observed_at": sample["observed_at"],
                "threshold": threshold, "threshold_version": f"{revision.id}:{h4_start}:{threshold}",
                "epoch": live["connection_epoch"], "mode": sample["observation_mode"], "frozen_atr": frozen}
    if binding.root_policy == "submit_observed_h4_demo_v1":
        current = chart_page(db, composite.id, "H4", count=1, revision_id=revision.id, provisional=True, now=at)
        roots = current["bars"]
        if not roots or roots[-1]["start"] != h4_start:
            fail("ANALYSIS_INPUT_PENDING", "Current observed H4 root unavailable")
        root = roots[-1]
        evidence["root"] = {"source_id": composite.id, "revision": revision.id, "h4_start": h4_start,
                            "observed_at": at, "low": root["low"], "high": root["high"],
                            "display_snapshot_id": current.get("display_snapshot_id")}
    return evidence
