"""Account-scoped MT4 Bid continuation of published Dukascopy histories."""
from decimal import Decimal

from sqlalchemy import BigInteger, select

from .composite_definitions import first_use, key
from .market_contracts import CandleBatch, DatasetIdentity, MinuteRow, QuoteEvent, RequestResult
from .storage import (
    CompositeRevision,
    Instrument,
    LiveState,
    MarketDataset,
    Preference,
    RealtimeMapping,
    instant,
    now_ms,
)
from .trading.models import Account

SYMBOLS = {"EUR/USD": "EURUSD", "XAU/USD": "XAUUSD", "USD/CAD": "USDCAD", "BTC/USD": "BTCUSD"}
MINUTE = 60000


def identity_for(account_id, binding, symbol, *, calendar_version="mt4-utc-m1-v1"):
    return DatasetIdentity(source="mt4", channel="dukascopy", environment=binding["environment"],
        account_scope="sha256:" + key([account_id, binding]), provider_symbol=symbol,
        basis="bid", calendar_version=calendar_version)


def current(db, identity):
    from .trading.market_binding import belongs
    parsed = DatasetIdentity.model_validate(identity)
    return any(belongs(ident, binding, parsed.provider_symbol, parsed)
        for ident, binding in db.execute(select(Account.id, Account.identity).where(
            Account.identity["environment"].as_string() == identity["environment"]))
        if binding["environment"] in {"demo", "live"} and "dukascopy" in binding["broker"].lower())


def register(db, dataset, acct, *, profile=None):
    from .market_datasets import register_dataset
    from .source_registry import collection_identity

    history = DatasetIdentity.model_validate(dataset.identity)
    symbol = SYMBOLS.get(history.provider_symbol)
    inst = db.get(Instrument, dataset.instrument_id)
    if (not symbol or (history.source, history.channel, history.environment, history.account_scope,
            history.mode, history.basis) != ("dukascopy", "python", "historical", "public", "base_m1", "bid")
            or inst.calendar != ("utc0" if symbol == "BTCUSD" else "ny17")
            or acct.identity["environment"] not in {"live", "demo"}
            or "dukascopy" not in acct.identity["broker"].lower()):
        raise ValueError("不支持的 MT4 行情绑定")
    rule = next((r for r in acct.snapshot.get("instruments", []) if r["symbol"] == symbol), None)
    if not rule or symbol not in acct.snapshot.get("quotes", {}):
        raise ValueError("终端未上报该品种")
    precision = max(0, -Decimal(rule["tick_size"]).normalize().as_tuple().exponent)
    identity = identity_for(acct.id, acct.identity, symbol)
    if profile is not None:
        if (acct.identity["environment"] != "demo" or symbol == "BTCUSD"
                or not profile.get("source_session") or profile["revision"] == identity.calendar_version):
            raise ValueError("A new calendar requires an explicit demo session")
        identity = identity_for(acct.id, acct.identity, symbol, calendar_version=profile["revision"])
    register_dataset(db, identity, logical_symbol=symbol, label=symbol, calendar=inst.calendar,
        precision=precision, asset_class=dataset.asset_class, volume_kind="unavailable", volume_unit=None,
        calendar_profile=profile)
    if not db.get(LiveState, identity.key):
        db.add(LiveState(dataset_id=identity.key))
    match = {"rule": "dukascopy-mt4-bid-v1", "basis": "bid", "historical_identity": dataset.identity,
             "target_identity": identity.model_dump(), "collection_identity": collection_identity(identity).model_dump(),
             "target_catalog": {"symbol": symbol, "precision": precision}}
    ident = key(match)
    if not db.get(RealtimeMapping, ident):
        db.add(RealtimeMapping(id=ident, permission_scope="workspace:default", dataset_id=dataset.id,
            target_dataset_id=identity.key, match=match))
    db.flush()
    return first_use(db, dataset.id, ident)


def provision(db):
    """Explicit operator command. Preserve all switches and selected mappings."""
    from .storage import DatasetMaintenance, HistoryVersion

    datasets = list(db.scalars(select(MarketDataset).join(DatasetMaintenance).where(
        DatasetMaintenance.archived.is_(False), MarketDataset.identity["source"].as_string() == "dukascopy",
        MarketDataset.identity["provider_symbol"].as_string().in_(SYMBOLS),
        MarketDataset.identity["basis"].as_string() == "bid",
        select(HistoryVersion.id).where(HistoryVersion.dataset_id == MarketDataset.id,
            HistoryVersion.status == "published").exists())))
    for acct in db.scalars(select(Account).where(Account.identity["environment"].as_string().in_(["demo", "live"]))):
        if "dukascopy" not in acct.identity["broker"].lower():
            continue
        for dataset in datasets:
            if sum(d.identity["provider_symbol"] == dataset.identity["provider_symbol"]
                   for d in datasets) != 1:
                continue
            symbol = SYMBOLS[dataset.identity["provider_symbol"]]
            if symbol in acct.snapshot.get("quotes", {}):
                composite = register(db, dataset, acct)
                yield symbol, acct.identity["environment"], composite


def snapshot(identity, state, stamp, active, *, valid=True):
    quote = state.quote if state else {}
    age = stamp - quote["source_time"] if quote else None
    received = stamp - state.received_at if state else None
    owned = bool(valid and state and state.connection == "connected" and 0 <= received <= 15000)
    fresh = bool(owned and active and quote and quote.get("tradeable") and state.epoch == quote["connection_epoch"]
                 and 0 <= age <= 15000)
    # Quote availability is not evidence of a verified exchange calendar.
    weekend = identity["provider_symbol"] != "BTCUSD" and instant(stamp).weekday() == 5
    confirmed = bool(fresh and 0 <= stamp - state.confirmed_end <= 120000 and state.ready)
    return dict(current_account=valid, owned=owned, realtime_enabled=active, quote_ready=fresh,
        candle_ready=False, sample_ready=fresh, confirmed_tail_ready=confirmed, quote_age_ms=age,
        connection="connected" if owned else "disconnected", authentication_hold=False,
        connection_error=None if owned else "disconnected", error_evidence={}, confirmation_error=None,
        market_session="closed" if weekend and not fresh else "unknown", next_session_at=None,
        calendar_verified=False, next_probe_at=None, observation_mode="stream_quote",
        quote=quote, forming={}, received_at=state.received_at if state else None, received_age_ms=received,
        connection_epoch=state.epoch if state else None, live_revision=state.revision if state else None,
        source_confirmed_end=state.confirmed_end if state else 0)


def minute_key(account_id, symbol):
    return "mt4-btc:" + account_id if symbol == "BTCUSD" else f"mt4-m1:{account_id}:{symbol}"


def publish_minutes(db, state, identity, tail):
    from sqlalchemy import select

    from .composite_inputs import apply_minutes, unfrozen
    from .confirmed_minutes import record
    from .storage import (
        CompositeMinute,
        CompositePreparation,
        MarketDataset,
        RealtimeMapping,
    )

    if not tail:
        return
    # Terminal startup snapshots can contain older M1 rows that arrived after
    # the composite already advanced its confirmed watermark. Replay only the
    # rows missing from an unfrozen MT4-backed composite; applying the full
    # three-day terminal tail on every tick would create needless writes.
    data = tail.value["rows"]
    missing = set()
    if data:
        revisions = db.execute(select(CompositeRevision.id, CompositeRevision.seam)
            .join(RealtimeMapping, CompositeRevision.mapping_id == RealtimeMapping.id)
            .join(MarketDataset, RealtimeMapping.target_dataset_id == MarketDataset.id)
            .join(CompositePreparation, CompositePreparation.revision_id == CompositeRevision.id)
            .where(MarketDataset.id == identity.key, unfrozen()))
        timestamps = [row[0] for row in data]
        for revision_id, seam in revisions:
            selected = [t for t in timestamps if t >= seam]
            if not selected:
                continue
            existing = set(db.scalars(select(CompositeMinute.start).where(
                CompositeMinute.revision_id == revision_id,
                CompositeMinute.start >= selected[0], CompositeMinute.start <= selected[-1])))
            missing.update(t for t in selected if t not in existing)

    revision = tail.value.get("revision", tail.value["last"])
    revision_changed = revision != state.recovery_cursor
    latest_end = data[-1][0] + MINUTE if data else 0
    selected_times = set(missing)
    # Corrections can precede the short overlap. Replaying their bounded keys
    # is idempotent and survives a skipped publication or a worker restart.
    if revision_changed:
        selected_times.update(tail.value.get("corrections", []))
    if revision_changed or state.confirmed_end != latest_end:
        selected_times.update(t for t, *_ in data if t >= state.confirmed_end - 5 * MINUTE)
    rows = tuple(MinuteRow(timestamp=t, open=o, high=h, low=low, close=c, complete=True)
        for t, o, h, low, c in data if t in selected_times)
    if rows:
        end = rows[-1].timestamp + MINUTE
        batch = CandleBatch(identity=identity, window_start=rows[0].timestamp, window_end=end,
            observed_at=now_ms(), result=RequestResult(status="data"), rows=rows, checkpoint=end,
            volume_kind="unavailable", volume_unit=None)
        apply_minutes(db, record(db, batch), reason="terminal_push")
        state.confirmed_end = max(state.confirmed_end, end)
        state.ready = True
    state.recovery_cursor = revision


def publish(db, account_id, binding, snap, generation, sequence, state, identity, stamp):
    from .display_observations import accept

    symbol = identity.provider_symbol
    from .trading.market_binding import belongs
    if not belongs(account_id, binding, symbol, identity) or state.dataset_id != identity.key:
        raise ValueError("MT4 行情账户不匹配")
    if not (generation and sequence and snap.get("broker_online") and snap.get("ea_online")
            and 0 <= stamp - snap["captured_at"] <= 15000):
        state.connection = "disconnected"
        return
    quote = snap.get("quotes", {}).get(symbol)
    if not quote:
        state.connection = "disconnected"
        return
    state.epoch, state.received_at = generation, snap["captured_at"]
    state.connection, state.heartbeat_at = "connected", state.received_at
    event = QuoteEvent(identity=identity, bid=quote["bid"], ask=quote["ask"],
        source_time=quote["observed_at"], received_at=state.received_at, tradeable=True,
        connection_epoch=generation, sequence=sequence)
    if (state.quote.get("source_time") != event.source_time
            or state.quote.get("connection_epoch") != generation
            or state.quote.get("bid") != event.bid or state.quote.get("ask") != event.ask):
        state.quote = event.model_dump(mode="json")
        state.revision += 1
        accept(db, state, event, stamp=stamp, profile={}, market_session="unknown")
    name = minute_key(account_id, symbol)
    last = db.scalar(select(Preference.value["last"].as_string().cast(BigInteger)).where(Preference.key == name))
    if last is not None and (state.confirmed_end != last + MINUTE or stamp // 60000 != state.recovery_started):
        publish_minutes(db, state, identity, db.get(Preference, name))
        state.recovery_started = stamp // 60000


def publish_all(db, account_id=None):
    ends = {}
    states = {s.dataset_id: (s, DatasetIdentity.model_validate(i)) for s, i in db.execute(
        select(LiveState, MarketDataset.identity).join(MarketDataset).where(
            MarketDataset.identity["source"].as_string() == "mt4").order_by(LiveState.dataset_id))}
    if not states:
        return ends
    stmt = select(Account).where(Account.identity["environment"].as_string().in_(["demo", "live"]))
    accounts = list(db.scalars(stmt if account_id is None else stmt.where(Account.id == account_id)))
    from .trading.market_binding import belongs
    # Pin all FK parents in dataset order before the first LiveState flush
    # or display admission lock, matching the other pricing writers.
    ids = sorted(k for k, (_, identity) in states.items() if any(
        belongs(a.id, a.identity, symbol, identity) for a in accounts for symbol in SYMBOLS.values()))
    if ids:
        list(db.scalars(select(MarketDataset.id).where(MarketDataset.id.in_(ids))
             .order_by(MarketDataset.id).with_for_update(read=True, key_share=True)))
        # A minute batch can hold preparation locks for multiple symbols.
        # Lock every selected live row before taking any preparation lock.
        list(db.scalars(select(LiveState).where(LiveState.dataset_id.in_(ids))
             .order_by(LiveState.dataset_id).with_for_update().execution_options(populate_existing=True)))
    for a in accounts:
        for symbol in SYMBOLS.values():
            for pair in states.values():
                if not belongs(a.id, a.identity, symbol, pair[1]):
                    continue
                previous = pair[0].confirmed_end
                publish(db, a.id, a.identity, a.snapshot, a.generation, a.sequence, *pair, now_ms())
                if pair[0].confirmed_end != previous:
                    from .publication_wakeup import OMS_CHANNEL, notify
                    notify(db, OMS_CHANNEL, a.id)
                ends[symbol] = min(ends.get(symbol, pair[0].confirmed_end), pair[0].confirmed_end)
    return ends


def sources(db, acct, *, ready=True):
    from .trading.market_binding import selected

    result = {}
    for symbol in SYMBOLS.values():
        if symbol == "BTCUSD":
            continue
        pair = selected(db, acct, symbol, ready=ready)
        if pair:
            r, _ = pair
            result[symbol] = dict(composite_id=r.composite_id, revision_id=r.id,
                                  calendar=r.rules["aggregation_calendar"])
    return result
