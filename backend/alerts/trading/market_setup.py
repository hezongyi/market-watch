"""Explicit Demo source preparation. No chart preferences, order or permission changes."""

import logging

from sqlalchemy import select

from ..calendar_profile import normalized_profile, session_from
from ..market_contracts import DatasetIdentity
from ..mt4_continuation import SYMBOLS, register
from ..storage import HistoryVersion, Instrument, MarketDataset, Preference, instant
from .market_binding import candidates
from .models import Account


def history_candidate(db, dataset, profile):
    from ..history_versions import create_version
    from ..market_datasets import register_dataset

    old = DatasetIdentity.model_validate(dataset.identity)
    original = db.get(Instrument, dataset.instrument_id)
    profile = normalized_profile(profile)
    if (
        old.source != "dukascopy"
        or old.environment != "historical"
        or old.provider_symbol not in ("EUR/USD", "USD/CAD", "XAU/USD")
        or old.basis != "bid"
        or original.calendar != "ny17"
        or not session_from(profile)
        or profile["revision"] == old.calendar_version
    ):
        raise ValueError("distinct verified history calendar required")
    new = DatasetIdentity.model_validate(
        {**old.model_dump(), "calendar_version": profile["revision"]}
    )
    parent = db.scalar(
        select(HistoryVersion)
        .where(HistoryVersion.dataset_id == dataset.id, HistoryVersion.status == "published")
        .order_by(HistoryVersion.published_at.desc())
        .limit(1)
    )
    if not parent:
        raise ValueError("missing published history")
    register_dataset(
        db,
        new,
        logical_symbol=dataset.logical_symbol,
        label=original.label,
        calendar=original.calendar,
        precision=original.precision,
        volume_kind=dataset.volume_kind,
        volume_unit=dataset.volume_unit,
        asset_class=dataset.asset_class,
        calendar_profile=profile,
    )
    db.scalar(select(MarketDataset.id).where(MarketDataset.id == new.key).with_for_update())
    existing = db.scalar(
        select(HistoryVersion.id)
        .where(
            HistoryVersion.dataset_id == new.key,
            HistoryVersion.start == parent.start,
            HistoryVersion.end == parent.end,
        )
        .limit(1)
    )
    return new.key, existing or create_version(db, new.key, parent.start, parent.end)


def prepare(db, acct, dataset, profile=None):
    if acct.identity.get("environment") != "demo":
        raise ValueError("Demo required")
    symbol = SYMBOLS.get(dataset.identity["provider_symbol"])
    if symbol not in ("EURUSD", "USDCAD", "XAUUSD"):
        raise ValueError("unsupported symbol")
    if profile is None:
        from .market_binding import LEGACY

        choices = [
            (r, d)
            for r, d in candidates(db, acct, symbol, ready=False)
            if d.identity["calendar_version"] == LEGACY
        ]
        if choices:
            if (
                len(choices) != 1
                or db.get(HistoryVersion, choices[0][0].history_version_id).dataset_id != dataset.id
            ):
                raise ValueError("legacy pairing already exists")
            return choices[0][0].id
    return register(db, dataset, acct, profile=profile).active_revision_id


def maintain(db, dataset_ids, at):
    """Operator allowlist of baselines. Discover new Demo identities after first quote."""
    baselines = {}
    for dataset_id in sorted(set(dataset_ids)):
        dataset = db.get(MarketDataset, dataset_id)
        if not dataset:
            raise ValueError("unknown Demo baseline")
        symbol = SYMBOLS.get(dataset.identity["provider_symbol"])
        if symbol not in ("EURUSD", "USDCAD", "XAUUSD") or symbol in baselines:
            raise ValueError("require a unique supported Demo baseline per symbol")
        baselines[symbol] = dataset
    for acct in db.scalars(
        select(Account).where(Account.identity["environment"].as_string() == "demo")
    ):
        if "dukascopy" not in acct.identity["broker"].lower():
            continue
        for symbol, dataset in baselines.items():
            if not symbol or symbol not in acct.snapshot.get("quotes", {}):
                continue
            if not next(candidates(db, acct, symbol, ready=False), None):
                prepare(db, acct, dataset)
            for revision, target in candidates(db, acct, symbol, ready=False):
                history = db.get(HistoryVersion, revision.history_version_id)
                for side, profile in (
                    ("history", history.manifest.get("calendar_profile")),
                    ("terminal", db.get(Instrument, target.instrument_id).calendar_profile),
                ):
                    session = session_from(profile)
                    if not session or instant(at + 30 * 86400000) < session.reviewed_end:
                        continue
                    key = f"oms.calendar.notice.{revision.id}.{side}"
                    if not db.get(Preference, key):
                        db.add(
                            Preference(
                                key=key, value={"at": at, "until": session.reviewed_end.isoformat()}
                            )
                        )
                        logging.getLogger(__name__).warning(
                            "OMS %s %s calendar review due %s",
                            symbol,
                            side,
                            session.reviewed_end.date(),
                        )
