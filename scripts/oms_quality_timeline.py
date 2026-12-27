"""One approved trend over archived versions. Pure analysis, no execution adapter."""

from decimal import Decimal
from types import SimpleNamespace

from alerts.observed_indicators import ObservedState
from alerts.trading.candle_quality import MINUTE, STRICT, assess, inspect_bar
from alerts.trading.entry_signal import confirmed
from alerts.trading.managed_exit import trend_price
from alerts.trading.order_target import risk_size
from alerts.trading.schemas import PriceSignal


def risk(rule, symbol, close, at):
    # Fixed archived USD tick value, SL and lot ceiling. Not a historical broker fill.
    spec = rule["contract"]
    if spec["symbol"] != symbol or any(
        not Decimal(str(spec[k])).is_finite() or Decimal(str(spec[k])) <= 0
        for k in ("tick_size", "tick_value", "lot_min", "lot_step")
    ):
        raise ValueError("invalid archived contract")
    account = SimpleNamespace(identity={"currency": "USD"}, snapshot={"instruments": [spec]})
    intent = SimpleNamespace(
        symbol=symbol,
        rule_version=spec["version"],
        lots=rule["lot_cap"],
        max_loss_usd=rule["budget_usd"],
    )
    lots = Decimal(risk_size(account, intent, close, rule["stop"], at))
    return dict(
        lots=str(lots),
        estimated_usd=str(
            lots
            * abs(Decimal(close) - Decimal(rule["stop"]))
            / Decimal(spec["tick_size"])
            * Decimal(spec["tick_value"])
        ),
    )


def timeline(archive, *, symbol, frame, left, right, as_of, policy):
    """Require the entire ordered schedule from the ATR seed through the plan deadline."""
    from alerts.capabilities.context import CapabilityError
    from alerts.composite_series import period

    rule = archive["rule"]
    source = PriceSignal.model_validate(rule["signal"])
    if not archive.get("calendar_hash") or as_of < left:
        raise ValueError("missing schedule evidence or invalid clock")
    if (
        source.basis != "trend"
        or source.timeframe != frame
        or rule["symbol"] != symbol
        or not source.history_version_id
        or not source.mapping_id
        or not left <= rule["started"] < rule["deadline"] <= right
    ):
        raise ValueError("archive does not match requested plan")
    schedule = [tuple(x) for x in archive["scheduled_periods"]]
    if (
        not schedule
        or schedule[0][0] != archive["atr_origin"]
        or any(period(a, frame, source.calendar) != (a, b) for a, b in schedule)
        or any(a[1] > b[0] for a, b in zip(schedule, schedule[1:]))
    ):
        raise ValueError("invalid trading calendar")
    # Prevent a lost bucket from silently shortening the trend's time axis.
    closed = set(map(tuple, archive.get("closed_periods", [])))
    cursor = schedule[0][0]
    for start, end in schedule:
        while cursor < start:
            expected = period(cursor, frame, source.calendar)
            if expected not in closed:
                raise ValueError("gap in schedule without a market closure")
            cursor = expected[1]
        if cursor != start or (start, end) in closed:
            raise ValueError("conflicting trading calendar")
        cursor = end
    while cursor < rule["deadline"]:
        expected = period(cursor, frame, source.calendar)
        if expected not in closed:
            raise ValueError("incomplete trading calendar")
        cursor = expected[1]
    index = {t: i for i, (t, _) in enumerate(schedule)}
    a, b = [index[p.start] for p in source.points]
    if schedule[b][1] > rule["started"]:
        raise ValueError("anchor unavailable at approval")
    previous_stamp = -1
    version = -1
    published = {}
    evaluated = {}
    cursor = next(
        (i for i, (_, end) in enumerate(schedule) if rule["started"] < end), len(schedule)
    )
    events = []
    candidate = None

    def result(status, **extra):
        return dict(
            kind="versioned_trend_shadow",
            symbol=symbol,
            timeframe=frame,
            policy=policy,
            as_of=as_of,
            revision=source.revision_id,
            history=source.history_version_id,
            calendar_hash=archive["calendar_hash"],
            input_revision=version,
            late=int(status == "ENTRY_WINDOW_MISSED"),
            status=status,
            events=events,
            observed=candidate,
            **extra,
        )

    for page in archive["versions"]:
        stamp = page["visible_at"]
        if stamp < previous_stamp or (stamp == previous_stamp and page["input_revision"] <= version):
            raise ValueError("unordered publication clock")
        previous_stamp = stamp
        if stamp > as_of:
            break
        if (
            page["input_revision"] < version
            or page["symbol"] != symbol
            or page["calendar_hash"] != archive["calendar_hash"]
            or any(
                page[k] != getattr(source, k)
                for k in (
                    "timeframe",
                    "calendar",
                    "composite_id",
                    "revision_id",
                    "history_version_id",
                    "mapping_id",
                )
            )
        ):
            return result("SOURCE_BINDING_CHANGED")
        if page["input_revision"] != version:
            published.clear()
        version = page["input_revision"]
        bars = {}
        last = -1
        for row in page["bars"]:
            start = row["start"]
            if (
                start <= last
                or start not in index
                or schedule[index[start]][1] != row["end"]
                or row["input_revision"] != version
                or row["composite_revision_id"] != source.revision_id
            ):
                raise ValueError("mixed or unordered candle input")
            last = start
            if row["end"] <= stamp:
                if published.setdefault(start, row) != row:
                    return result("SOURCE_BINDING_CHANGED")
                bars[index[start]] = row
        if stamp <= rule["started"]:
            continue

        def signature(i):
            if i not in bars:
                return None
            r = bars[i]
            return [
                r[k] for k in ("open", "high", "low", "close", "complete", "source_confirmed")
            ] + [
                r.get(k)
                for k in (
                    "minutes",
                    "session_conflict",
                    "gap_before",
                    "coverage_complete",
                    "time_closed",
                )
            ]

        if any(signature(i) != v for i, v in evaluated.items()):
            return result("SOURCE_BINDING_CHANGED")
        facts = {}
        for i, row in bars.items():
            evidence = row.get("minutes", {})
            facts[i] = inspect_bar(
                row,
                frame,
                stamp,
                expected=evidence.get("expected"),
                observed=evidence.get("observed"),
            )
        while cursor < len(schedule):
            start, end = schedule[cursor]
            if end >= rule["deadline"] or end > stamp:
                break
            deadline = min(rule["deadline"], end + source.window_minutes * MINUTE)
            reason = None
            for i in range(a, cursor + 1):
                if i not in bars:
                    reason = "MISSING_PERIOD"
                    break
                purposes = [
                    source.points[0].field
                    if i == a
                    else source.points[1].field
                    if i == b
                    else "index"
                ]
                if i >= cursor - 1:
                    purposes.append("close")
                for purpose in purposes:
                    check = assess(facts[i], purpose, policy)
                    if not check.allowed:
                        reason = check.reason
                        break
                if reason:
                    break

            def record(reason):
                events.append(
                    dict(
                        start=start,
                        close_at=end,
                        visible_at=stamp,
                        input_revision=version,
                        reason=reason,
                    )
                )

            if reason:
                record(reason)
                break
            rows = [bars[i] for i in range(a, cursor + 1)]
            try:
                level = trend_price(rows, source.points)
                prior = trend_price(rows[:-1], source.points)
            except CapabilityError as error:
                return result(error.code)
            hit = confirmed(
                rows[-1]["close"],
                level,
                source.direction,
                previous=rows[-2]["close"],
                prior_level=prior,
            )
            evaluated.update({i: signature(i) for i in range(a, cursor + 1)})
            if not hit:
                record("NO_CROSS")
                cursor += 1
                continue
            candidate = dict(
                start=start,
                close_at=end,
                threshold=str(level),
                prior_level=str(prior),
                close=rows[-1]["close"],
                deadline=deadline,
            )
            if stamp >= deadline:
                record("ENTRY_WINDOW_MISSED")
                return result("ENTRY_WINDOW_MISSED")
            if (
                cursor < 14
                or any(i not in bars for i in range(cursor + 1))
                or any(
                    not assess(facts[i], "atr", STRICT).allowed
                    for i in range(cursor - 14, cursor + 1)
                )
            ):
                record("ATR_COVERAGE")
                break
            if any(facts[i].grade == "C" for i in range(cursor + 1)):
                record("ATR_SEED_UNVERIFIED")
                break
            engine = ObservedState({"name": "ATR", "params": {"period": 14}})
            for i in range(cursor + 1):
                values = engine.step(bars[i])
            if not engine.last_initialized or not values["value"] > 0:
                record("ATR_NOT_READY")
                break
            try:
                estimate = risk(rule, symbol, candidate["close"], stamp)
            except CapabilityError as error:
                return result(error.code)
            record("INPUTS_READY")
            return result(
                "INPUTS_READY", atr=str(values["value"]), algorithm=engine.algorithm, **estimate
            )
    if candidate and as_of >= candidate["deadline"]:
        return result("ENTRY_WINDOW_MISSED")
    if cursor < len(schedule) and schedule[cursor][1] < rule["deadline"]:
        end = schedule[cursor][1]
        if as_of >= min(rule["deadline"], end + source.window_minutes * MINUTE):
            return result("MISSED_VERIFICATION")
        if as_of >= end:
            return result("PENDING")
    return result("EXPIRED" if as_of >= rule["deadline"] else "WATCHING")
