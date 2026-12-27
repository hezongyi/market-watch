"""Offline coverage replay. Reads exported snapshots only, never contacts a broker."""

import argparse
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from alerts.trading.candle_quality import (
    BOUNDED,
    LIMITS,
    STRICT,
    assess,
    inspect_bar,
    policy_digest,
)


def timestamp(text):
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Provide explicit time zone")
    return int(dt.timestamp() * 1000)


def replay(page, symbol, frame, left, right, as_of, policy):
    started = time.perf_counter()
    if (page["symbol"], page["timeframe"]) != (symbol, frame) or not left < right <= as_of:
        raise ValueError("snapshot identity or interval mismatch")
    bars = page["bars"]
    if any(a["end"] > b["start"] for a, b in zip(bars, bars[1:])):
        raise ValueError("unordered or overlapping bars")
    counts = Counter()
    examples = []
    window = []
    for bar in bars:
        if bar["end"] > right:
            break
        if (
            bar.get("composite_revision_id") != page["revision_id"]
            or bar.get("input_revision") != page["input_revision"]
        ):
            raise ValueError("mixed revisions")
        evidence = bar.get("minutes", {})
        f = inspect_bar(
            bar, frame, as_of, expected=evidence.get("expected"), observed=evidence.get("observed")
        )
        window = (window + [f])[-512:]
        if bar["start"] < left:
            continue
        counts["bars"] += 1
        counts[f.grade] += 1
        for purpose in ("index", "price", "open", "close", "high", "low", "atr"):
            counts[purpose] += int(assess(f, purpose, policy).allowed)
        if len(window) < 3:
            continue
        counts["candidates"] += 1
        legacy = all(x.grade == "A" for x in window)
        scoped = all(x.grade == "A" for x in window[-3:])
        line = all(assess(x, "index", policy).allowed for x in window[-3:])
        close = line and all(assess(x, "close", policy).allowed for x in window[-2:])
        atr = len(window) >= 15 and all(x.grade == "A" for x in window[-15:])
        counts.update(
            legacy=int(legacy),
            scoped=int(scoped),
            line=int(line),
            close_pair=int(close),
            atr_inputs=int(atr),
            joint_inputs=int(close and atr),
            unknown=int(f.grade == "C"),
        )
        if legacy != scoped or scoped != close:
            examples.append(
                dict(
                    start=f.start,
                    anchors=[x.start for x in window[-3:-1]],
                    first_block=next(x.start for x in window if x.grade != "A"),
                )
            )
    return dict(
        kind="static_coverage_only",
        symbol=symbol,
        timeframe=frame,
        calendar=page["calendar"],
        revision=page["revision_id"],
        input_revision=page["input_revision"],
        history=page["history_version_id"],
        seam=page["seam"],
        policy=policy,
        policy_hash=policy_digest(policy, frame),
        limits=LIMITS[frame],
        interval=[left, right],
        as_of=as_of,
        counts=dict(counts),
        differences=examples,
        queries=0,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
        synthetic=synthetic(frame, policy),
        execution=None,
        false_entries=None,
        missed=None,
        late=None,
        atr_delta=None,
        risk_delta=None,
    )


def replay_versions(pages, **params):
    # An archive must explicitly record publication time. Never backdate a later snapshot.
    previous = -1
    identity = None
    version = -1
    for page in pages:
        stamp = page["visible_at"]
        if stamp < previous or (stamp == previous and page["input_revision"] <= version):
            raise ValueError("unordered publication clock")
        previous = stamp
        if stamp > params["as_of"]:
            break
        current = (
            page["revision_id"],
            page["history_version_id"],
            page["calendar"],
            page["composite_id"],
        )
        if (identity and current != identity) or page["input_revision"] < version:
            raise ValueError("changed source or reversed input")
        identity = current
        version = page["input_revision"]
        if stamp > params["left"]:
            yield replay(page, **{**params, "as_of": stamp, "right": min(params["right"], stamp)})


def synthetic(frame, policy):
    """Known-truth close crossings. A gap inside the TR window vetoes risk."""
    from alerts.trading.candle_quality import MINUTE
    from alerts.trading.entry_signal import confirmed

    n = {"H1": 60, "H4": 240, "D1": 1440}[frame]
    total, run = LIMITS[frame]
    slots = list(range(0, n * MINUTE, MINUTE))
    cases = {
        "intact": [],
        "ordinary": [4],
        "high": [5],
        "low": [6],
        "open": [0],
        "total_limit": list(range(8, 8 + 2 * total, 2)),
        "over_total": list(range(8, 10 + 2 * total, 2)),
        "run_limit": list(range(10, 10 + run)),
        "over_run": list(range(10, 11 + run)),
        "whole": list(range(n)),
    }
    for i in (1, 2, 3):
        cases["tail_" + str(i)] = [n - i]
    result = Counter()
    differences = []
    for direction in ("above", "below"):
        for hit in (False, True):
            base = 99 if direction == "above" else 101
            closes = [base] * n
            closes[-1] = 200 - base if hit else base
            for name, missing in cases.items():
                seen = set(missing)
                indices = [i for i in range(n) if i not in seen]
                close = closes[indices[-1]] if indices else base
                bar = dict(
                    start=0,
                    end=n * MINUTE,
                    open=base,
                    high=102 if 5 not in seen else max(base, close),
                    low=98 if 6 not in seen else min(base, close),
                    close=close,
                    complete=not missing,
                    source_confirmed=True,
                )
                facts = inspect_bar(
                    bar, frame, n * MINUTE, expected=slots, observed=[slots[i] for i in indices]
                )
                decision = assess(facts, "close", policy)
                crossed = decision.allowed and confirmed(
                    close, 100, direction, previous=base, prior_level=100
                )
                risk_ok = assess(facts, "atr", policy).allowed
                candidate = crossed and risk_ok
                result.update(
                    cases=1,
                    reference=int(hit),
                    close_cross=int(crossed),
                    joint_cross=int(candidate),
                    false_entries=int(candidate and not hit),
                    missed=int(hit and not candidate),
                    unsafe_extremes=int(candidate and bool(missing)),
                )
                if hit != candidate:
                    differences.append(
                        dict(
                            direction=direction,
                            case=name,
                            reason="ATR_COVERAGE" if crossed else decision.reason,
                        )
                    )
    return dict(kind="synthetic_horizontal_trend", counts=dict(result), differences=differences)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("symbol", "timeframe", "from", "to", "as-of", "snapshot", "output"):
        p.add_argument("--" + k, required=True)
    p.add_argument("--policy", choices=(STRICT, BOUNDED), default=STRICT)
    args = vars(p.parse_args())
    data = json.loads(Path(args["snapshot"]).read_text())
    params = dict(
        symbol=args["symbol"],
        frame=args["timeframe"],
        left=timestamp(args["from"]),
        right=timestamp(args["to"]),
        as_of=timestamp(args["as_of"]),
        policy=args["policy"],
    )
    if isinstance(data, dict) and "versions" in data:
        if __package__:
            from .oms_quality_timeline import timeline
        else:
            from oms_quality_timeline import timeline
        report = timeline(data, **params)
    else:
        report = (
            list(replay_versions(data, **params))
            if isinstance(data, list)
            else replay(data, **params)
        )
    Path(args["output"]).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
