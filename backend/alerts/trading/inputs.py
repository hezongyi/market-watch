"""Read existing self-built live/indicator facts; never substitute execution quotes."""

from decimal import Decimal

from ..storage import CompositeRevision, HistoryVersion, MarketComposite
from .conditions import atr_threshold
from .domain import fail


def observation(db, revision, at):
    from ..composite_quotes import live_snapshot
    from ..price_alert_evaluator import eligibility
    from ..storage import MarketDataset, RealtimeMapping

    mapping = db.get(RealtimeMapping, revision.mapping_id)
    target = db.get(MarketDataset, mapping.target_dataset_id)
    if target.identity["source"] != "mt4":
        eligibility(db, revision, mode="intrabar", now=at, lock=False)
        return live_snapshot(db, revision, now=at), False
    from ..mt4_continuation import current, snapshot
    from ..storage import CompositePreparation, LiveState

    if db.get(CompositePreparation, revision.id).state.get("revision_frozen"):
        fail("SOURCE_BINDING_CHANGED", "MT4 行情修订已冻结")
    # A chart switch never changes the approved account's subscription.
    live = snapshot(target.identity, db.get(LiveState, target.id), at, True, valid=current(db, target.identity))
    return live, True


def composite_sample(db, binding, previous, *, at):
    from ..composite_chart import chart_page
    from ..composite_quotes import sampled_observation
    from ..composite_series import period
    from ..fixed_indicators import outputs, request
    from ..observed_indicators import OBSERVED

    revision = db.get(CompositeRevision, binding.revision_id)
    composite = db.get(MarketComposite, binding.composite_id)
    if (not revision or not composite or revision.composite_id != composite.id or
            composite.permission_scope != "workspace:default" or
            revision.rules["aggregation_calendar"] != binding.calendar):
        fail("SOURCE_BINDING_CHANGED", "Approved self-built revision/calendar unavailable")
    # Same ownership, session, authentication and realtime gates as price rules.
    live, terminal = observation(db, revision, at)
    sample = sampled_observation(live)
    if (not sample or not live.get("confirmed_tail_ready") or
            (not terminal and (live.get("market_session") != "scheduled_open" or live.get("calendar_verified") is not True)) or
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


def candle_capture_bar(db, binding, start, *, at):
    """Read one confirmed source candle and its shared ATR14 output."""
    from . import btc_feed
    if binding.composite_id.startswith(btc_feed.PREFIX):
        return btc_feed.closed(db, binding, start, at)
    from ..composite_chart import chart_page
    from ..composite_series import period
    from ..fixed_indicators import outputs, request
    from ..observed_indicators import OBSERVED

    revision = db.get(CompositeRevision, binding.revision_id)
    composite = db.get(MarketComposite, binding.composite_id)
    if (not revision or not composite or revision.composite_id != composite.id or
            revision.rules["aggregation_calendar"] != binding.calendar):
        fail("SOURCE_BINDING_CHANGED", "Approved capture revision/calendar unavailable")
    if (binding.history_version_id and binding.history_version_id != revision.history_version_id) or (
            binding.mapping_id and binding.mapping_id != revision.mapping_id):
        fail("SOURCE_BINDING_CHANGED", "Pinned capture history/mapping changed")
    left, right = period(start, binding.timeframe, binding.calendar)
    # ATR14 needs a full confirmed lookback; requesting only the target candle
    # plus one neighbor leaves the shared indicator permanently uninitialized.
    page = chart_page(db, composite.id, binding.timeframe, before=right, count=16,
                      revision_id=revision.id, now=at)
    bar = next((item for item in page["bars"] if item["start"] == left and
                item["end"] == right and item.get("source_confirmed") is True), None)
    if not bar or right > at:
        fail("ANALYSIS_INPUT_PENDING", "Requested capture candle is not confirmed and closed")
    run = request(db, page, {"name": "ATR", "params": {"period": 14}}, stamp=right,
                  input_policy=OBSERVED)
    rows = outputs(db, run, left, right) if run.status == "complete" else []
    value = next((item for item in rows if item["start"] == left and item.get("initialized")), None)
    if not value:
        fail("ANALYSIS_INPUT_PENDING", "Source ATR14 is warming up")
    atr = Decimal(str(value["values"]["value"]))
    if not atr.is_finite() or atr <= 0:
        fail("ANALYSIS_INPUT_PENDING", "Source ATR14 is unavailable")
    return {"bar": bar, "atr": str(atr), "run_id": run.id,
            "revision_id": revision.id, "input_revision": page["input_revision"],
            "history_version_id": page["history_version_id"], "history_revision": page["history_revision"],
            "algorithm": run.algorithm}


def candle_capture_sample(db, binding, *, at):
    """Return current closed reference candle and the currently forming candle identity."""
    from . import btc_feed
    if binding.composite_id.startswith(btc_feed.PREFIX):
        return btc_feed.sample(db, binding, at)
    from ..composite_quotes import sampled_observation
    from ..composite_series import period

    revision = db.get(CompositeRevision, binding.revision_id)
    if not revision or revision.rules["aggregation_calendar"] != binding.calendar:
        fail("SOURCE_BINDING_CHANGED", "Approved capture revision/calendar unavailable")
    if (binding.history_version_id and binding.history_version_id != revision.history_version_id) or (
            binding.mapping_id and binding.mapping_id != revision.mapping_id):
        fail("SOURCE_BINDING_CHANGED", "Pinned capture history/mapping changed")
    live, terminal = observation(db, revision, at)
    sample = sampled_observation(live)
    if (not sample or not live.get("confirmed_tail_ready") or
            (not terminal and (live.get("market_session") != "scheduled_open" or live.get("calendar_verified") is not True)) or
            not 0 <= at - sample["observed_at"] <= 15_000):
        fail("ANALYSIS_INPUT_PENDING", "Capture source quote/confirmation is not ready")
    current_start, current_end = period(at, binding.timeframe, binding.calendar)
    from ..composite_chart import chart_page
    from ..fixed_indicators import outputs, request
    from ..observed_indicators import OBSERVED

    # Include enough source candles for the shared ATR14 calculation to warm up.
    page = chart_page(db, binding.composite_id, binding.timeframe, before=current_start,
                      count=16, revision_id=binding.revision_id, now=at)
    candidates = [bar for bar in page["bars"] if bar["end"] <= current_start and bar.get("source_confirmed")]
    if not candidates:
        fail("ANALYSIS_INPUT_PENDING", "No latest confirmed reference candle is available")
    bar = candidates[-1]
    run = request(db, page, {"name": "ATR", "params": {"period": 14}}, stamp=current_start,
                  input_policy=OBSERVED)
    rows = outputs(db, run, bar["start"], bar["end"]) if run.status == "complete" else []
    value = next((item for item in rows if item["start"] == bar["start"] and item.get("initialized")), None)
    if not value:
        fail("ANALYSIS_INPUT_PENDING", "Source ATR14 is warming up")
    latest = {"bar": bar, "atr": str(value["values"]["value"]), "run_id": run.id,
              "revision_id": binding.revision_id, "input_revision": page["input_revision"],
              "history_version_id": page["history_version_id"], "history_revision": page["history_revision"],
              "algorithm": run.algorithm}
    reference = latest["bar"]
    from .candle_capture import levels

    prices = levels(reference, latest["atr"])
    return {"source": "candle_capture_v1", "observed_at": sample["observed_at"],
            "quote": str(sample["value"]), "epoch": live["connection_epoch"],
            "mode": sample["observation_mode"], "timeframe": binding.timeframe,
            "calendar": binding.calendar, "reference_start": reference["start"],
            "reference_end": reference["end"], "reference_bar": reference,
            "atr14": latest["atr"], "entry": prices["entry"], "initial_sl": prices["initial_sl"],
            "current_bar_start": current_start, "current_bar_end": current_end,
            "revision_id": latest["revision_id"], "input_revision": latest["input_revision"],
            "history_version_id": latest["history_version_id"],
            "history_revision": latest["history_revision"], "indicator_run_id": latest["run_id"],
            "indicator_algorithm": latest["algorithm"]}
