"""Ordered synthetic FX feed. Only the sandbox supplies this input."""

from decimal import Decimal

from ..composite_series import period
from ..domain import Calendar, scheduled_open
from ..storage import instant
from ..trading.market_inputs import HistoryPolicy, MarketInputs
from ..trading.schemas import Snapshot


class Tape:
    def __init__(self, at):
        self.at = at
        self.quotes = {}
        self.minutes = {}
        self.listeners = []
        self.breaks = []
        self._closed = {}

    def session_info(self, policy=HistoryPolicy.ACCOUNT):
        return {"oms_market": MarketInputs(self, policy)}

    def advance(self, at):
        if type(at) is not int or at < self.at:
            raise ValueError("Invalid virtual time")
        self.at = at

    def quote(self, symbol, bid, ask):
        b, a = Decimal(bid), Decimal(ask)
        if not (b.is_finite() and a.is_finite() and 0 < b <= a):
            raise ValueError("Invalid spread")
        if any(left <= self.at < right for left, right in self.breaks):
            raise ValueError("Frozen holiday closure")
        if not scheduled_open(instant(self.at), Calendar.NY17, gold=symbol == "XAUUSD"):
            raise ValueError("Market closed")
        start, end = period(self.at, "M1", "ny17")
        row = self.minutes.setdefault(symbol, {}).setdefault(
            start, dict(start=start, end=end, open=b, high=b, low=b, synthetic=True)
        )
        row.update(high=max(row["high"], b), low=min(row["low"], b), close=b)
        self.quotes[symbol] = dict(
            bid=str(b), ask=str(a), observed_at=self.at, broker_time=str(self.at)
        )
        for listener in self.listeners:
            listener(symbol, b, a)

    def observation(self, revision, at):
        q = self.quotes[revision.rules["symbol"]]
        t = q["observed_at"]
        return dict(
            owned=True,
            quote=dict(q, source_time=t, tradeable=True),
            quote_age_ms=at - t,
            received_at=t,
            received_age_ms=at - t,
            confirmed_tail_ready=True,
            market_session="scheduled_open",
            calendar_verified=True,
        )

    def closed(self, symbol, frame, at):
        # Aggregate an immutable closed prefix once. A cursor may never see a later bar.
        limit = min(at, self.at)
        rows = self._closed.setdefault((symbol, frame), [])
        start, end = 0, 0
        if rows:
            start = end = rows[-1]["end"]
        if end and limit < end:
            return [row for row in rows if row["end"] <= limit]
        bucket = {}
        for minute in self.minutes.get(symbol, {}).values():
            if rows and minute["start"] < rows[-1]["end"]:
                continue
            if minute["start"] >= end:
                start, end = period(minute["start"], frame, "ny17")
            if end > limit:
                break
            row = bucket.setdefault(
                start,
                dict(
                    start=start,
                    end=end,
                    open=minute["open"],
                    high=minute["high"],
                    low=minute["low"],
                    observed_minutes=0,
                    time_closed=True,
                    source_confirmed=True,
                ),
            )
            row.update(
                high=max(row["high"], minute["high"]),
                low=min(row["low"], minute["low"]),
                close=minute["close"],
                observed_minutes=row["observed_minutes"] + 1,
            )
            row["complete"] = row["observed_minutes"] * 60000 == end - start
        rows.extend(
            {k: str(v) if isinstance(v, Decimal) else v for k, v in row.items()}
            for row in bucket.values()
        )
        return list(rows)


IDENTITY = dict(
    broker="mock",
    server="demo",
    login="123456",
    environment="demo",
    currency="USD",
    terminal_id="isolated-mock",
)


def synthetic_snapshot(tape, *, practice=False):
    if not practice and "EURUSD" not in tape.quotes:
        tape.quote("EURUSD", "1.10000", "1.10010")
    return Snapshot(
        ticket_identity_v1=True,
        file_ticket_identity_v1=True,
        pending_fill_identity_v1=True,
        pending_gtc_v1=True,
        file_pending_gtc_v1=True,
        pending_expiry_v1=True,
        split_pending_expiry_v1=True,
        pending_expiry_receipt_v1=True,
        broker_credit="0",
        closed_net="0",
        cash_operations=[],
        broker_clock=tape.at // 1000,
        identity=IDENTITY,
        sequence=1,
        captured_at=tape.at,
        ea_online=True,
        broker_online=True,
        trading_allowed=True,
        balance="10000",
        equity="10000",
        free_margin="10000",
        instruments=[
            {
                "symbol": "EURUSD",
                "version": "v1",
                "tick_size": "0.00001",
                "tick_value": "1",
                "lot_min": "0.01",
                "lot_step": "0.01",
                "lot_max": "10",
                "stop_distance": "0.00010",
                "freeze_distance": "0",
                "margin_per_lot": "1000",
                "trade_allowed": True,
            }
        ],
        quotes=tape.quotes,
        orders=[],
        history=[],
        history_from=None,
        history_truncated=True,
        complete=True,
    ).model_dump()
