"""Compare the legacy BTC tail to the terminal composite without registering work."""
import json
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import select

from ..composite_chart import chart_page
from ..mt4_continuation import identity_for
from ..observed_indicators import ObservedState
from ..storage import CompositeRevision, MarketComposite, RealtimeMapping, Session, now_ms
from . import btc_feed
from .candle_capture import capture_period, levels, protection_level
from .models import Account
from .order_target import price, short_target


def compare(db, acct, frame, at):
    target = identity_for(acct.id, acct.identity, "BTCUSD")
    revision = db.scalar(select(CompositeRevision).join(
        MarketComposite, MarketComposite.active_revision_id == CompositeRevision.id
    ).join(RealtimeMapping, RealtimeMapping.id == CompositeRevision.mapping_id).where(
        RealtimeMapping.target_dataset_id == target.key, MarketComposite.permission_scope == "workspace:default"))
    if not revision or revision.rules["aggregation_calendar"] != "utc0":
        raise ValueError("No bound UTC composite")
    version = btc_feed.history(db, revision.history_version_id)
    binding = SimpleNamespace(composite_id=btc_feed.PREFIX + acct.id, calendar="utc",
                              history_version_id=version.id, revision_id=version.id, timeframe=frame)
    end = capture_period(at, frame, "utc")[0]
    start = capture_period(end - 1, frame, "utc")[0]
    old = btc_feed.closed(db, binding, start, at)
    page = chart_page(db, revision.composite_id, frame, before=end, count=600, revision_id=revision.id, now=at)
    bars = page["bars"]
    if not bars or bars[-1]["end"] != end or not bars[-1].get("source_confirmed"):
        raise ValueError("Waiting for closed composite candle")
    engine = ObservedState({"name": "ATR", "params": {"period": 14}}, source_start=version.start)
    for bar in bars:
        values = engine.step(bar)
    rule = next(r for r in acct.snapshot["instruments"] if r["symbol"] == "BTCUSD")
    intent = SimpleNamespace(symbol="BTCUSD", rule_version=rule["version"], lots="0.10", max_loss_usd="250")

    def rounded(bar, atr):
        result = short_target(acct, intent, levels(bar, atr), at)
        result["protection"] = price(protection_level(bar, atr), rule, up=True)
        return result

    atr = str(values["value"])
    prior, shared = rounded(old["bar"], old["atr"]), rounded(bars[-1], atr)
    different = [k for k in ("start", "end", "open", "high", "low", "close")
                 if Decimal(bars[-1][k]) != Decimal(old["bar"][k])]
    return dict(frame=frame, end=end, seam_delta_ms=version.end - revision.seam,
                input_revision=page["input_revision"], warmup=len(bars), different=different,
                atr_delta=str(Decimal(atr) - Decimal(old["atr"])), legacy=prior, shared=shared,
                matches=not different and all(Decimal(prior[k]) == Decimal(shared[k]) for k in prior))


if __name__ == "__main__":
    with Session(autoflush=False) as db:
        accounts = db.scalars(select(Account).where(Account.identity["environment"].as_string() == "demo"))
        stamp = now_ms()
        reports = [compare(db, account, tf, stamp) for account in accounts
                   if "BTCUSD" in account.snapshot.get("quotes", {}) for tf in ("H4", "D1")]
        print(json.dumps(reports))
        if not reports or not all(item["matches"] for item in reports):
            raise SystemExit(1)
