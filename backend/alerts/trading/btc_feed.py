"""Dukascopy UTC Bid history continued with the bound terminal's closed M1."""
from decimal import Decimal

from sqlalchemy import select

from ..history_artifacts import read_artifact
from ..storage import (
    DatasetMaintenance,
    HistoryReclamation,
    HistoryVersion,
    Instrument,
    MarketDataset,
    Preference,
)
from . import models as m
from .candle_capture import levels
from .domain import fail

PREFIX = "mt4-btc:"
MINUTE = 60000


def history(db, version_id=None):
    stmt = (select(HistoryVersion).join(MarketDataset, MarketDataset.id == HistoryVersion.dataset_id)
            .join(Instrument, Instrument.id == MarketDataset.instrument_id)
            .where(Instrument.symbol == "BTC/USD", Instrument.source == "dukascopy",
                   Instrument.basis == "bid", Instrument.calendar == "utc0", HistoryVersion.status == "published"))
    stmt = stmt.where(~select(HistoryReclamation.version_id).where(
        HistoryReclamation.version_id == HistoryVersion.id).exists())
    if not version_id:
        stmt = stmt.where(~select(DatasetMaintenance.dataset_id).where(
            DatasetMaintenance.dataset_id == MarketDataset.id, DatasetMaintenance.archived.is_(True)).exists())
    if version_id:
        stmt = stmt.where(HistoryVersion.id == version_id)
    return db.scalar(stmt.order_by(HistoryVersion.end.desc(), HistoryVersion.published_at.desc()).limit(1))


def source(db, acct):
    if "dukascopy" not in acct.identity["broker"].lower():
        return None
    version = history(db)
    if version:
        return {"composite_id": PREFIX + acct.id, "revision_id": version.id, "calendar": "utc"}


def retention_start(db, account_id, cutoff):
    from .domain import ACTIVE

    pending = select(m.Command.plan_id).where(m.Command.account_id == account_id, m.Command.state.in_(ACTIVE))
    for spec in db.scalars(select(m.Revision.spec).join(m.Plan, (m.Plan.id == m.Revision.plan_id) &
            (m.Plan.approved_version == m.Revision.version)).where(m.Plan.account_id == account_id,
            (m.Plan.state.not_in(("archived", "completed")) | m.Plan.id.in_(pending)))):
        for step in spec["steps"]:
            condition = step.get("condition") or {}
            binding = condition.get("capture") or condition.get("signal")
            if binding and binding["composite_id"] == PREFIX + account_id:
                version = history(db, binding["revision_id"])
                if version:
                    cutoff = min(cutoff, version.end)
    return cutoff


def save_minutes(db, account_id, minutes, stamp, symbol="BTCUSD", *, recover=False):
    from ..mt4_continuation import minute_key
    if not minutes:
        return
    key = minute_key(account_id, symbol)
    tail = db.get(Preference, key)
    cutoff = stamp - 7 * 86400000
    if symbol == "BTCUSD" and tail and tail.value["rows"][0][0] < cutoff:
        cutoff = retention_start(db, account_id, cutoff)
    data = {r[0]: r for r in tail.value["rows"] if r[0] >= cutoff} if tail else {}
    corrections = {t for t in tail.value.get("corrections", []) if t in data} if tail else set()
    for row in minutes:
        t = row[0]
        o, h, low, c = map(Decimal, row[1:])
        if (t % MINUTE or not stamp - 3 * 86400000 <= t <= stamp - MINUTE
                or not 0 < low <= min(o, c) <= max(o, c) <= h):
            return
        if symbol != "BTCUSD" and t in data and tuple(map(Decimal, data[t][1:])) != (o, h, low, c):
            corrections.add(t)
        data[t] = row
    value = {"last": max(data), "rows": [data[t] for t in sorted(data)]}
    if corrections:
        value["corrections"] = sorted(corrections)
    if tail:
        if recover:
            from .minute_recovery import schedule
            schedule(db, account_id, symbol, tail.value["last"], sorted(minutes), stamp)
        if tail.value['rows'] != value['rows']:
            tail.value = {**value, 'revision': stamp}
    else:
        db.add(Preference(key=key, value=value))


def bars(db, binding, end, *, limit=600):
    version = history(db, binding.revision_id)
    if not version or version.id != binding.history_version_id or binding.calendar != "utc":
        fail("SOURCE_BINDING_CHANGED", "BTCUSD 历史版本已变化")
    width = {"M1": MINUTE, "H1": 3600000, "H4": 14400000, "D1": 86400000}[binding.timeframe]
    fixed = read_artifact(db, version.id, binding.timeframe, end=end, limit=limit, newest_first=True)
    result = {b["start"]: dict(b) for b in fixed if b["start"] < end and b["end"] <= end}
    if end > version.end:
        tail = db.get(Preference, binding.composite_id)
        rows = [r for r in tail.value["rows"] if version.end <= r[0] < end] if tail else []
        cursor = version.end
        for t, o, h, low, c in rows:
            if t - cursor > 5 * MINUTE:
                fail("ANALYSIS_INPUT_PENDING", "BTCUSD 历史与实时分钟线之间尚有缺口")
            cursor = t + MINUTE
            start = t // width * width
            b = result.setdefault(start, {"start": start, "end": start + width, "open": o,
                                          "high": h, "low": low, "observed_minutes": 0})
            b.update(high=max(b["high"], h, key=Decimal), low=min(b["low"], low, key=Decimal),
                     close=c, observed_minutes=b["observed_minutes"]+1, source_confirmed=True, time_closed=True)
        # MT4 may not roll to a new minute until its first tick arrives.
        # Never freeze a new signal from a missing final minute.
        if cursor != end:
            fail("ANALYSIS_INPUT_PENDING", "等待 BTCUSD 已收盘分钟线")
        for b in result.values():
            if b["end"] > version.end:
                b["expected_minutes"] = width // MINUTE
                b["complete"] = b["coverage_complete"] = b["observed_minutes"] == width // MINUTE
    ordered = [result[t] for t in sorted(result)]
    if len(ordered) < 15 or ordered[-1]["end"] != end:
        fail("ANALYSIS_INPUT_PENDING", "BTCUSD ATR14 历史不足")
    return ordered


def closed(db, binding, start, at):
    width = {"M1": MINUTE, "H1": 3600000, "H4": 14400000, "D1": 86400000}[binding.timeframe]
    if start % width or start + width > at:
        fail("ANALYSIS_INPUT_PENDING", "BTCUSD 参考柱未收盘")
    series = bars(db, binding, start + width)
    atr = Decimal(0)
    for index, bar in enumerate(series[1:], 1):
        prior = Decimal(series[index-1]["close"])
        tr = max(Decimal(bar["high"]), prior) - min(Decimal(bar["low"]), prior)
        atr = atr + tr / 14 if index <= 14 else (13 * atr + tr) / 14
    if series[-1].get("source_confirmed") is not True or series[-1].get("time_closed") is False:
        fail("ANALYSIS_INPUT_PENDING", "等待 BTCUSD 参考柱确认")
    if atr <= 0:
        fail("ANALYSIS_INPUT_PENDING", "BTCUSD ATR14 尚不可用")
    return {"bar": series[-1], "atr": str(atr), "history_revision": binding.revision_id}


def sample(db, binding, at):
    acct = db.get(m.Account, binding.composite_id.removeprefix(PREFIX))
    quote = acct.snapshot.get("quotes", {}).get("BTCUSD") if acct else None
    if not quote or not 0 <= at - quote["observed_at"] <= 15000:
        fail("QUOTE_STALE", "等待最新 BTCUSD Bid")
    width = {"M1": MINUTE, "H1": 3600000, "H4": 14400000, "D1": 86400000}[binding.timeframe]
    end = at // width * width
    item = closed(db, binding, end - width, at)
    return {"source": "candle_capture_v1", "observed_at": quote["observed_at"],
            "quote": quote["bid"], "calendar": "utc", "timeframe": binding.timeframe,
            "reference_start": end-width, "reference_end": end, "reference_bar": item["bar"],
            "atr14": item["atr"], "history_revision": item["history_revision"], "current_bar_start": end, "current_bar_end": end+width,
            "revision_id": binding.revision_id, "history_version_id": binding.history_version_id,
            "indicator_algorithm": "wilder14", **levels(item["bar"], item["atr"])}
