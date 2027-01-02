"""Portfolio extrema use simultaneous exit-side marks. All costs are signed."""

from decimal import Decimal


def performance(frames, until, *, risk=None, settlements=None, complete=True):
    first = last = None
    closed = {}
    marks = []
    active = {}
    live = set()
    for frame in frames:
        active = {}
        for order in frame["orders"]:
            key = order["ticket"]
            if order["status"] == "pending":
                continue
            if first is None:
                first = frame["at"]
            if order["status"] == "closed":
                if key not in closed:
                    closed[key] = order.get("profit")
                    last = frame["at"]
                elif closed[key] != order.get("profit"):
                    raise ValueError("Conflicting final profit")
            elif order["status"] == "position":
                if key in closed or key in active:
                    raise ValueError("Ambiguous ticket lifecycle")
                active[key] = order
            else:
                raise ValueError("Unexpected ticket status")
        if live - active.keys() - closed.keys():
            raise ValueError("Missing open position")
        live = set(active)
        if active:
            if any(o.get("profit") is None for o in active.values()):
                complete = False
            else:
                marks.append(sum(Decimal(o["profit"]) for o in active.values()))
    if first is None:
        return None
    pending = any(o["status"] == "pending" for o in frames[-1]["orders"])
    result = dict(
        held_ms=(until if active else last) - first,
        open_lots=str(sum((Decimal(o["lots"]) for o in active.values()), Decimal(0))),
        initial_risk=risk,
        realized=None,
        r_multiple=None,
        sampling="ordered_ticks",
    )
    if marks and complete:
        result.update(
            low=str(min(marks)), high=str(max(marks)), floating=str(marks[-1]) if active else None
        )
    if not complete or not closed or not settlements:
        return result
    net = Decimal(0)
    for key, gross in closed.items():
        row = settlements.get(key) or {}
        if gross is None or any(row.get(k) is None for k in ("commission", "swap", "rate")):
            return result
        rate = Decimal(row["rate"])
        if rate <= 0 or not rate.is_finite():
            return result
        net += (Decimal(gross) + Decimal(row["commission"]) + Decimal(row["swap"])) * rate
    result["realized"] = str(net)
    if not active and not pending and risk and Decimal(risk) > 0:
        result["r_multiple"] = str(net / Decimal(risk))
    return result
