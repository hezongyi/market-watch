"""Read existing self-built live/indicator facts; never substitute execution quotes."""

from decimal import Decimal

from ..storage import CompositeRevision, HistoryVersion, MarketComposite
from .conditions import atr_threshold
from .domain import fail


def observation(db, revision, at):
    if db.info.get("simulation_feed") is not None and db.get_bind().dialect.name == "sqlite":
        return db.info["simulation_feed"].observation(revision, at), False
    from ..composite_quotes import live_snapshot
    from ..price_alert_evaluator import eligibility
    from ..storage import MarketDataset, RealtimeMapping

    mapping = db.get(RealtimeMapping, revision.mapping_id)
    target = db.get(MarketDataset, mapping.target_dataset_id)
    if target.identity["source"] != "mt4":
        from ..price_alert_reasons import Unavailable
        try:
            eligibility(db, revision, mode="intrabar", now=at, lock=False)
        except Unavailable as error:
            fail("ANALYSIS_INPUT_PENDING", str(error))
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
    from ..fixed_indicators import outputs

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
        run = atr_job(db, page, h4_start)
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


def confirmed_page(db, revision, binding, before, at):
    from ..composite_chart import chart_page
    from ..live_window import lower_bound

    try:
        return chart_page(db, binding.composite_id, binding.timeframe, before=before,
                          count=16, revision_id=revision.id, now=at, retained=revision.seam < lower_bound(at))
    except ValueError as error:
        fail("ANALYSIS_INPUT_PENDING", str(error))


def candle_capture_bar(db, binding, start, *, at, atr_period=14):
    """Read one confirmed source candle and its shared ATR output."""
    from . import btc_feed
    if binding.composite_id.startswith(btc_feed.PREFIX):
        return btc_feed.closed(db, binding, start, at)
    from ..composite_series import period
    revision = db.get(CompositeRevision, binding.revision_id)
    composite = db.get(MarketComposite, binding.composite_id)
    if (not revision or not composite or revision.composite_id != composite.id or
            revision.rules["aggregation_calendar"] != binding.calendar):
        fail("SOURCE_BINDING_CHANGED", "Approved capture revision/calendar unavailable")
    if (binding.history_version_id and binding.history_version_id != revision.history_version_id) or (
            binding.mapping_id and binding.mapping_id != revision.mapping_id):
        fail("SOURCE_BINDING_CHANGED", "Pinned capture history/mapping changed")
    left, right = period(start, binding.timeframe, binding.calendar)
    # The chart page locates the target. H1/H4/D1 use the full-origin job below.
    page = confirmed_page(db, revision, binding, right, at)
    bar = next((item for item in page["bars"] if item["start"] == left and
                item["end"] == right and item.get("source_confirmed") is True), None)
    if left != start or not bar or right > at:
        fail("ANALYSIS_INPUT_PENDING", "Requested capture candle is not confirmed and closed")
    return confirmed_atr(db, page, bar, right, atr_period=atr_period)


def confirmed_atr(db, page, bar, stamp, *, atr_period=14):
    """Both reference and protection use the same confirmed inputs."""
    left, right = bar["start"], bar["end"]
    # M1 is an accelerated *demo-only* acceptance mode. Replaying the entire
    # multi-year M1 history for every minute would make a short protection
    # check wait behind millions of bars. A confirmed 16-bar window contains
    # the 14-period ATR warmup plus the previous close and is recomputed for
    # each closed candle. H4/D1 keep the durable full-origin shared run below.
    if page.get("timeframe") == "M1":
        from ..chart_indicators import calculate

        bars = [item for item in page.get("bars", [])
                if item.get("source_confirmed") is True and item.get("complete") is True]
        if len(bars) < 15 or not any(item.get("start") == left for item in bars):
            fail("ANALYSIS_INPUT_PENDING", f"Source ATR{atr_period} is warming up")
        result = calculate(bars, {"name": "ATR", "params": {"period": 14}})
        values = result["series"][0]["values"]
        index = next((i for i, item in enumerate(bars) if item["start"] == left), None)
        raw = values[index]["value"] if index is not None else None
        if raw is None:
            fail("ANALYSIS_INPUT_PENDING", f"Source ATR{atr_period} is warming up")
        atr = Decimal(str(raw))
        if not atr.is_finite() or atr <= 0:
            fail("ANALYSIS_INPUT_PENDING", f"Source ATR{atr_period} is unavailable")
        return {"confirmed_at": right, "bar": bar, "atr": str(atr),
                "run_id": f"m1-window:{page['revision_id']}:{right}",
                "revision_id": page["revision_id"], "input_revision": page["input_revision"],
                "history_version_id": page["history_version_id"],
                "history_revision": page["history_revision"], "algorithm": "atr14-m1-window-v1"}

    from sqlalchemy import func, select

    from ..fixed_indicators import outputs
    from ..storage import CompositeMinuteInput, FixedIndicatorRun

    run = atr_job(db, page, stamp, atr_period=atr_period)
    selected = run if run.status == "complete" else None
    if selected is None:
        # Live M1 arrivals advance the composite input revision every minute.
        # They do not invalidate an ATR whose closed-candle boundary is before
        # those arrivals. Reuse the latest completed observed run only when no
        # changed M1 input at or before this candle exists in the newer revision.
        candidates = db.scalars(select(FixedIndicatorRun).where(
            FixedIndicatorRun.group_key == run.group_key,
            FixedIndicatorRun.status == "complete",
            FixedIndicatorRun.target_end == right,
            FixedIndicatorRun.cursor >= right,
            FixedIndicatorRun.input_revision < page.get("input_revision", 0),
        ).order_by(FixedIndicatorRun.input_revision.desc()).limit(32))
        for candidate in candidates:
            changed_before_close = db.scalar(select(func.min(CompositeMinuteInput.start)).where(
                CompositeMinuteInput.revision_id == page["revision_id"],
                CompositeMinuteInput.input_revision > candidate.input_revision,
                CompositeMinuteInput.input_revision <= page.get("input_revision", 0),
                CompositeMinuteInput.start < right,
            ))
            if changed_before_close is None:
                selected = candidate
                break
    rows = outputs(db, selected, left, right) if selected is not None else []
    value = next((item for item in rows if item["start"] == left and item.get("initialized")), None)
    if not value:
        fail("ANALYSIS_INPUT_PENDING", f"Source ATR{atr_period} is warming up")
    atr = Decimal(str(value["values"]["value"]))
    if not atr.is_finite() or atr <= 0:
        fail("ANALYSIS_INPUT_PENDING", f"Source ATR{atr_period} is unavailable")
    return {"confirmed_at": right, "bar": bar, "atr": str(atr), "run_id": selected.id, "run_input_revision": selected.input_revision,
            "revision_id": page["revision_id"], "input_revision": page["input_revision"],
            "history_version_id": page["history_version_id"], "history_revision": page["history_revision"],
            "algorithm": selected.algorithm}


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
    page = confirmed_page(db, revision, binding, current_start, at)
    candidates = [bar for bar in page["bars"] if bar["end"] <= current_start and bar.get("source_confirmed")]
    if not candidates:
        fail("ANALYSIS_INPUT_PENDING", "No latest confirmed reference candle is available")
    bar = candidates[-1]
    latest = confirmed_atr(db, page, bar, current_start)
    reference = latest["bar"]
    from .candle_capture import levels
    from .entry_signal import capture_offset_sample
    prices = levels(reference, latest["atr"])
    return {**capture_offset_sample(db, binding, latest, at), "source": "candle_capture_v1", "observed_at": sample["observed_at"],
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

def atr_job(db, page, stamp, *, atr_period=14):
    """Never wait for ordinary indicator capacity inside an account transaction."""
    from ..config import settings
    from ..fixed_indicators import request
    from ..indicator_demands import DemandCapacity
    from ..observed_indicators import OBSERVED
    from .market_compute import enqueue, targets

    scoped = bool(settings.oms_compute_pairs) and any(
        rev == page["revision_id"] and frame == page["timeframe"]
        for _, rev, frame in targets(db, settings.oms_compute_pairs))
    try:
        job = request(db, page, {"name": "ATR", "params": {"period": atr_period}},
                      stamp=stamp, input_policy=OBSERVED, trading=scoped, nonblocking=True)
    except DemandCapacity:
        fail("ANALYSIS_INPUT_PENDING", "交易指标正在等待计算容量")
    if scoped and job.status == "pending":
        enqueue(db, job)
    return job
