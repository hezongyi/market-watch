"""Replay confirmed demo composites through chart SMA9 and OMS without granting permission."""

import argparse
import json
from decimal import Decimal

from alerts.capabilities.context import CapabilityError
from alerts.chart_indicators import calculate
from alerts.storage import Session, now_ms
from alerts.trading import boundaries, managed_exit, market_basis
from alerts.trading import models as m
from alerts.trading.entry_signal import sma_pair
from alerts.trading.schemas import Boundary, ExitCandleSource
from sqlalchemy import select


def compare(bars, scheduled):
    """Check chart parity and actual strict crossings. Never infer touches from OHLC."""
    chart = calculate(bars, {"name":"SMA", "params":{"period":9}})["series"][0]["values"]
    result = dict(closed=len(bars), comparable=0, above=0, below=0,
                  incomplete=0, missing_period=0, latest_ready=False)
    for i in range(9, len(bars)):
        window = bars[i-9:i+1]
        if any(not b.get("complete") or not b.get("source_confirmed") or b.get("session_conflict")
               for b in window):
            result["incomplete"] += 1
            continue
        if any(a["end"] != b["start"] and scheduled(a["end"], b["start"])
               for a,b in zip(window,window[1:])):
            result["missing_period"] += 1
            continue
        previous, level = sma_pair(window,9)
        for actual, row in zip((previous,level),chart[i-1:i+1],strict=True):
            if row["value"] is None or abs(actual-Decimal(str(row["value"]))) > Decimal("0.0000001"):
                raise ValueError(f"Chart mismatch at {bars[i]['end']}")
        result["comparable"] += 1
        result["latest_ready"] = i == len(bars)-1
        for direction in ("above","below"):
            policy = Boundary(basis="sma9_v1",confirmation="close",direction=direction)
            _,hit = boundaries.advance(policy,{},started=window[-2]["end"],bar=window[-1],prior=window[-2],
                level=level,live_level=level,previous=previous,quote=None,side="bid",elapsed=0)
            sign = 1 if direction=="above" else -1
            prices = [Decimal(str(b["close"])) for b in window]
            expected = (sign*(9*prices[-1]-sum(prices[1:])) > 0 and
                        sign*(9*prices[-2]-sum(prices[:-1])) <= 0)
            if bool(hit) != expected:
                raise ValueError(f"Crossing mismatch at {bars[i]['end']}")
            result[direction] += int(expected)
    return result


def report(db, acct, count, at):
    if acct.identity["environment"] != "demo" or not 11 <= count <= 2000:
        raise ValueError("Expected a demo account and 11–2000 bars")
    symbols = {"EURUSD","USDCAD","XAUUSD"}
    sources = market_basis.sources(db,acct,symbols)
    for symbol in sorted(symbols):
        if symbol not in sources:
            yield dict(symbol=symbol,issue="SOURCE_NOT_READY")
            continue
        for frame in ("H4","D1"):
            source = ExitCandleSource(timeframe=frame, **{
                k:sources[symbol][k] for k in ("composite_id","revision_id","calendar")})
            bars = managed_exit.candles(db,source,symbol,at,count)
            def gap(start, end, src=source):
                return next(managed_exit.scheduled_bars(db,src,start,end),None) is not None
            row = compare(bars,gap) if bars else {"closed":0,"latest_ready":False}
            try:
                managed_exit.latest_complete_bar(db,source,bars,at)
            except CapabilityError as error:
                row.update(latest_ready=False,latest_issue=error.code)
            yield dict(symbol=symbol,timeframe=frame,revision=source.revision_id,
                       last_end=bars[-1]["end"] if bars else None,**row)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count",type=int,default=1500)
    args = parser.parse_args()
    with Session() as db:
        acct, = [a for a in db.scalars(select(m.Account).where(m.Account.enabled.is_(True)))
                 if a.identity["environment"]=="demo"]
        for item in report(db,acct,args.count,now_ms()):
            print(json.dumps(item),flush=True)
        db.rollback()


if __name__ == "__main__":
    main()
