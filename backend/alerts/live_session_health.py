"""Read-only finite session configuration health, separate from quote readiness."""

import hashlib

from sqlalchemy import select

from .calendar_profile import session_from
from .config import settings
from .live_session import effective_profile, session_evidence
from .storage import Instrument, MarketDataset, now_ms

EXPIRING_MS = 24 * 60 * 60 * 1000
IDENTITY_FIELDS = ("source", "channel", "environment", "provider_symbol", "account_scope")
SAFE_FIELDS = ("source", "channel", "environment", "provider_symbol", "basis", "calendar_version")


def inspect(identity, profile, *, at):
    """Invalid identity/format wins over dates; [start,end) and market minutes differ."""
    profile = effective_profile(identity, profile)
    result = {"identity": {key: identity.get(key) for key in SAFE_FIELDS},
              "profile_revision": None, "reviewed_start": None, "reviewed_end": None,
              "checked_at": at, "status": "missing", "reason": "missing_profile",
              "market_session": "unknown", "calendar_verified": False, "next_session_at": None}
    try:
        session = session_from(profile)
        if not session:
            return result
        result.update(profile_revision=profile["revision"],
                      reviewed_start=session.reviewed_start.isoformat(),
                      reviewed_end=session.reviewed_end.isoformat())
        if any(getattr(session, key) != identity.get(key) for key in IDENTITY_FIELDS):
            return {**result, "status": "identity_mismatch", "reason": "identity_mismatch"}
        start, end = (int(moment.timestamp() * 1000)
                      for moment in (session.reviewed_start, session.reviewed_end))
        if at < start:
            status = "not_yet_valid"
        elif at >= end:
            status = "expired"
        elif end - at <= EXPIRING_MS:
            status = "expiring"
        else:
            status = "valid"
        evidence = session_evidence(identity, profile, at)
        return {**result, "status": status,
                "reason": evidence["profile_reason"] or status,
                **{key: evidence[key] for key in ("market_session", "calendar_verified", "next_session_at")}}
    except (ValueError, TypeError, KeyError):
        return {**result, "status": "invalid", "reason": "invalid_profile"}


def summary(db, *, at=None):
    from .market_usage import composite_targets, wanted_instruments
    from .realtime_switch import configured

    stamp = now_ms() if at is None else at
    scope = "sha256:" + hashlib.sha256(settings.oanda_account_id.encode()).hexdigest()
    wanted = wanted_instruments(db, now=stamp)
    dependencies = composite_targets(db, wanted)
    residents = {value.strip() for value in settings.oanda_resident_symbols.split(",") if value.strip()}
    selected, seen_symbols = [], set()
    for row in db.scalars(select(MarketDataset).order_by(MarketDataset.id)):
        identity = row.identity
        if not settings.oanda_account_id or any(identity.get(key) != value for key, value in {
                "source": "oanda", "channel": "v20", "environment": "practice", "account_scope": scope}.items()):
            continue
        if not (row.id in dependencies or row.instrument_id in wanted
                or configured(db, row.instrument_id) is True
                or identity.get("provider_symbol") in residents):
            continue
        instrument = db.get(Instrument, row.instrument_id)
        selected.append({"dataset_id": row.id, **inspect(
            identity, instrument.calendar_profile if instrument else {}, at=stamp)})
        seen_symbols.add(identity.get("provider_symbol"))
    # A configured resident that has not been registered must not silently disappear.
    for symbol in sorted(residents - seen_symbols):
        identity = {"source": "oanda", "channel": "v20", "environment": "practice",
                    "account_scope": scope, "provider_symbol": symbol}
        selected.append({"dataset_id": None, **inspect(identity, {}, at=stamp)})
    counts = {status: sum(row["status"] == status for row in selected) for status in (
        "valid", "expiring", "expired", "not_yet_valid", "missing", "identity_mismatch", "invalid")}
    return {"checked_at": stamp, "expiring_within_ms": EXPIRING_MS, "items": selected,
            "counts": counts, "unused_profiles": sorted(set(settings.oanda_live_session_profiles) -
                                                        {row["identity"]["provider_symbol"] for row in selected})}
