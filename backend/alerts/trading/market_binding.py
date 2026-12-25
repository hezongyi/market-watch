"""An explicit Demo calendar choice selects new plans only, never rewrites existing ones."""

from sqlalchemy import select

from ..calendar_profile import session_from
from ..market_contracts import DatasetIdentity
from ..storage import (
    CompositePreparation,
    CompositeRevision,
    HistoryVersion,
    Instrument,
    LiveState,
    MarketComposite,
    MarketDataset,
    Preference,
    RealtimeMapping,
    instant,
)
from .domain import digest

LEGACY = "mt4-utc-m1-v1"


def belongs(account_id, account, symbol, identity):
    from ..mt4_continuation import identity_for

    if identity.calendar_version != LEGACY and (
        account.get("environment") != "demo" or symbol == "BTCUSD"
    ):
        return False
    return identity == identity_for(
        account_id, account, symbol, calendar_version=identity.calendar_version
    )


def preference(acct, symbol):
    return "oms.market.binding." + digest([acct.id, acct.identity, symbol])


def candidates(db, acct, symbol, *, ready=True):
    from ..mt4_continuation import identity_for

    base = identity_for(acct.id, acct.identity, symbol)
    q = (
        select(CompositeRevision, MarketDataset)
        .select_from(MarketComposite)
        .join(CompositeRevision, MarketComposite.active_revision_id == CompositeRevision.id)
        .join(RealtimeMapping, CompositeRevision.mapping_id == RealtimeMapping.id)
        .join(MarketDataset, MarketDataset.id == RealtimeMapping.target_dataset_id)
        .join(LiveState, LiveState.dataset_id == MarketDataset.id)
        .where(
            MarketComposite.permission_scope == "workspace:default",
            RealtimeMapping.permission_scope == MarketComposite.permission_scope,
            CompositeRevision.composite_id == MarketComposite.id,
            MarketDataset.identity["account_scope"].as_string() == base.account_scope,
            MarketDataset.identity["provider_symbol"].as_string() == symbol,
        )
    )
    if ready:
        q = q.where(LiveState.ready.is_(True))
    for rev, dataset in db.execute(q):
        identity = DatasetIdentity.model_validate(dataset.identity)
        if (
            dataset.id == identity.key
            and belongs(acct.id, acct.identity, symbol, identity)
            and rev.rules["aggregation_calendar"] == "ny17"
        ):
            yield rev, dataset


def selected(db, acct, symbol, *, ready=True):
    choice = db.get(Preference, preference(acct, symbol))
    # Resolve identity before readiness. A second mapping must not become the
    # default just because the first one temporarily stopped receiving ticks.
    matches = []
    for rev, target in candidates(db, acct, symbol, ready=False):
        if choice:
            if (
                choice.value.get("composite") != rev.composite_id
                or choice.value.get("mapping") != rev.mapping_id
            ):
                continue
        elif target.identity["calendar_version"] != LEGACY:
            continue
        matches.append((rev, target))
    if len(matches) != 1:
        return None
    rev, target = matches[0]
    if ready and not db.get(LiveState, target.id).ready:
        return None
    return rev, target


def choose(db, acct, symbol, revision_id, *, review, at):
    """Operator-only, fail closed if the reviewed head changed during preparation."""
    from .candle_quality import verify_session_identity

    if (
        acct.identity["environment"] != "demo"
        or not review.strip()
        or symbol not in {"EURUSD", "USDCAD", "XAUUSD"}
    ):
        raise ValueError("reviewed demo source required")
    pair = next(((r, d) for r, d in candidates(db, acct, symbol) if r.id == revision_id), None)
    if not pair:
        raise ValueError("unknown or inactive revision")
    rev, target = pair
    head = db.get(MarketComposite, rev.composite_id, with_for_update=True, populate_existing=True)
    prep = db.get(CompositePreparation, rev.id, with_for_update=True, populate_existing=True)
    if (
        head.active_revision_id != revision_id
        or not prep
        or prep.state.get("revision_frozen")
        or not 0 <= at - prep.confirmed_end <= 120000
    ):
        raise ValueError("stale or frozen revision")
    history = db.get(HistoryVersion, rev.history_version_id)
    original = db.get(MarketDataset, history.dataset_id)
    if (
        history.status != "published"
        or not history.published_at
        or history.published_at > at
        or original.id != head.dataset_id
    ):
        raise ValueError("history is not available")
    if target.identity["calendar_version"] != LEGACY:
        for dataset, profile, stamp in (
            (original, history.manifest.get("calendar_profile"), rev.seam - 1),
            (target, db.get(Instrument, target.instrument_id).calendar_profile, at),
        ):
            session = session_from(profile)
            if (
                not session
                or "shadow" in profile["revision"].lower()
                or not session.reviewed_start <= instant(stamp) < session.reviewed_end
                or profile["revision"] != dataset.identity["calendar_version"]
            ):
                raise ValueError("review period does not cover binding")
            verify_session_identity(profile, dataset.identity)
    db.merge(
        Preference(
            key=preference(acct, symbol),
            value=dict(
                composite=head.id,
                mapping=rev.mapping_id,
                reviewed_revision=rev.id,
                review=review,
                at=at,
            ),
        )
    )
    db.flush()
