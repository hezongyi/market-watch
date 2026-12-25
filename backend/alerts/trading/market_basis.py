"""Bind new level predicates to self-built data and keep old approvals unchanged."""
from ..capabilities.context import CapabilityError
from ..storage import CompositeRevision
from .domain import fail


def sources(db, acct, symbols):
    from ..mt4_continuation import sources as terminal
    from .btc_feed import source
    from .service import capture_sources

    selected = capture_sources(db, symbols, calendars=("ny17", "utc0"))
    from .market_binding import candidates
    bindings = terminal(db, acct, ready=False)
    for symbol in set(symbols) - bindings.keys():
        if symbol in {"EURUSD","XAUUSD","USDCAD"} and next(candidates(db,acct,symbol,ready=False),None):
            selected.pop(symbol, None)
    selected.update(bindings)
    if "BTCUSD" in symbols and (btc := source(db, acct)):
        selected["BTCUSD"] = btc
    return selected


def bind_levels(db, acct, body, *, required):
    from ..history_retention import lock_reference_values
    from .btc_feed import PREFIX
    from .service import check_terminal

    steps = [s for s in body["steps"] if (s.get("exit_window_seconds") and
        ((s.get("condition") or {}).get("managed_exit") or {}).get("candle")) or (s.get("condition") or {}).get("kind") in {
        "scale_v1", "drawdown_r", "at_or_above", "at_or_below", "trail_after_r", "protection_v1", "boundary_v1"}]
    if not steps:
        return
    choices = sources(db, acct, {s["intent"]["symbol"] for s in steps})
    for step in steps:
        symbol = step["intent"]["symbol"]
        condition = step["condition"]
        selected = choices.get(symbol)
        if not selected:
            if required or step.get("exit_window_seconds") or step.get("portions") or condition.get("market") or condition["kind"] in {"scale_v1","protection_v1","boundary_v1"}:
                fail("SOURCE_BINDING_CHANGED", "缺少唯一可用的自建行情，请检查品种绑定")
            continue
        if selected["composite_id"].startswith(PREFIX):
            binding = {**selected, "history_version_id": selected["revision_id"]}
            lock_reference_values(db, {"history_version_id": selected["revision_id"]})
        else:
            rev = db.get(CompositeRevision, selected["revision_id"])
            check_terminal(db, acct, rev, symbol)
            binding = {**selected, "history_version_id": rev.history_version_id, "mapping_id": rev.mapping_id}
            lock_reference_values(db, {"composite_revision_id": rev.id})
        if condition.get("market") and condition["market"] != binding:
            fail("SOURCE_BINDING_CHANGED", "已选自建行情版本不匹配")
        candle = (condition.get("managed_exit") or {}).get("candle")
        if candle and any(
                candle[k] != binding[k] for k in ("revision_id", "calendar", "composite_id")):
            fail("SOURCE_BINDING_CHANGED", "保护周期与自建行情不一致")
        if condition["kind"] not in {"close_above","close_below","line_above","line_below","after_bars"}:
            condition["market"] = binding


def reference_quote(db, acct, symbol, binding, at):
    from ..composite_quotes import sampled_observation
    from .btc_feed import PREFIX
    from .inputs import observation

    if binding["composite_id"].startswith(PREFIX):
        if symbol != "BTCUSD" or binding["composite_id"] != PREFIX + acct.id:
            fail("SOURCE_BINDING_CHANGED", "行情账户不一致")
        quote = acct.snapshot.get("quotes", {}).get(symbol)
        if quote and 0 <= at - quote["observed_at"] <= 15000:
            return {**quote, "revision_id": binding["revision_id"]}
        fail("QUOTE_STALE", "等待 BTCUSD 接续行情")
    revision = db.get(CompositeRevision, binding["revision_id"])
    if (not revision or revision.composite_id != binding["composite_id"]
            or binding.get("mapping_id", revision.mapping_id) != revision.mapping_id
            or binding.get("history_version_id", revision.history_version_id) != revision.history_version_id):
        fail("SOURCE_BINDING_CHANGED", "行情版本已变更")
    live, _ = observation(db, revision, at)
    sample = sampled_observation(live)
    if (not sample or not live.get("confirmed_tail_ready") or not sample.get("observed_at")
            or not 0 <= at - sample["observed_at"] <= 15000):
        fail("QUOTE_STALE", "等待自建行情")
    return {"bid": str(sample["value"]), "ask": (sample.get("quote") or {}).get("ask"),
            "observed_at": sample["observed_at"], "revision_id": revision.id}


def level_quote(db, acct, step, legacy, at):
    if not step.condition.market:
        return legacy
    try:
        return reference_quote(db, acct, step.intent.symbol, step.condition.market.model_dump(exclude_none=True), at)
    except CapabilityError as error:
        if error.code in {"ANALYSIS_INPUT_PENDING", "SOURCE_NOT_READY"}:
            fail("QUOTE_STALE", "等待获批行情")
        raise


def shortcuts(db, acct, symbols, at):
    result = {}
    for symbol, source in sources(db, acct, symbols).items():
        try:
            quote = reference_quote(db, acct, symbol, source, at)
            if quote.get("ask"):
                result[symbol] = quote
        except CapabilityError:
            continue
    return result
