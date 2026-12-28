"""Offline only. Read sanitized observations (one JSON object per opportunity) on stdin.

Always distinguish measured decisions from price-only counterfactuals. No DB or broker calls.
"""

import json
import sys
from collections import Counter, defaultdict
from decimal import Decimal

from alerts.trading.opening_execution import replay


def compare(rows):
    groups = defaultdict(list)
    for row in rows:
        policy = row["policy"]
        tape = row.get("tape")
        start = row.get("start")
        confirmed = row.get("confirmed_at")
        expected = policy.get("expected")
        deadline = policy["deadline"]
        until = min(deadline, row.get("session_end") or deadline)
        sample = dict(
            expected=expected,
            start=start,
            confirmed_at=confirmed,
            deadline=deadline,
            until=until if policy.get("retest") else None,
        )
        groups[policy["symbol"]].append(sample)
        if (
            row.get("verified") is not True
            or (policy.get("retest") and not row.get("session_end"))
            or not tape
            or not start
            or not confirmed
            or not start <= confirmed <= row["captured_at"]
            or len(tape["ticks"]) < 2
            or tape["sequence"] < len(tape["ticks"])
            or tape["since"] >= start
            or any(
                not 0 < Decimal(b) <= Decimal(a) or t > row["captured_at"]
                for t, b, a in tape["ticks"]
            )
            or any(a[0] > b[0] for a, b in zip(tape["ticks"], tape["ticks"][1:]))
            or [t[0] for t in tape["ticks"][:2]] != [start, confirmed]
            or tape.get("tradable") != [True] * len(tape["ticks"])
        ):
            sample["missing"] = True
            continue
        for clock, origin in (("fixed", expected), ("recovery", start)):
            if not origin:
                continue
            end = min(origin + 300000, until)
            result = replay(
                dict(policy, start=origin, window=end),
                {"cursor": tape["sequence"] - len(tape["ticks"])},
                tape,
                row["captured_at"],
                Decimal(row["max_spread"]),
                row["captured_at"],
            )
            decision = result.get("reason") or result.get("branch") or "original"
            if not result.get("terminal") and (
                result.get("uncertain") or result.get("stable", 0) < 2
            ):
                decision = "unconfirmed"
            if confirmed >= end or row["captured_at"] >= end:
                decision = result.get("reason") or "outside_window"
            sample[clock] = dict(window=end, price_path=decision, peak=result.get("peak"))
        sample["spread"] = str(Decimal(tape["ticks"][-1][2]) - Decimal(tape["ticks"][-1][1]))
        if row.get("first_executable") is not None:
            sample["latency_ms"] = row["first_executable"] - start
        if row.get("actual_risk") is not None and row.get("estimated_risk") is not None:
            sample["risk_delta"] = str(Decimal(row["actual_risk"]) - Decimal(row["estimated_risk"]))
        if row.get("dispatch_count") is not None:
            sample["duplicate_dispatches"] = max(0, row["dispatch_count"] - 1)
    report = {}
    for symbol, samples in groups.items():
        valid = [s for s in samples if not s.get("missing")]
        counts = Counter(s["recovery"]["price_path"] for s in valid)
        report[symbol] = dict(
            total=len(samples),
            verified=len(valid),
            missing_rate=(len(samples) - len(valid)) / len(samples),
            price_paths=dict(counts),
            samples=samples,
        )
    return report


if __name__ == "__main__":
    print(json.dumps(compare(json.loads(line) for line in sys.stdin if line.strip()), indent=2))
