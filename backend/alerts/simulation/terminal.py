"""Virtual dealer. Matches existing tickets before the OMS sees each quote."""

import json
from decimal import Decimal

from adapters.mt4.agent.journal import canonical
from adapters.mt4.agent.mock import MockTerminal

from ..domain import Calendar, scheduled_open
from ..storage import instant
from ..trading.domain import check_order_grid
from .market import IDENTITY


def amount(value):
    """Serialize virtual account money within the snapshot decimal contract."""
    return format(value, ".10f").rstrip("0").rstrip(".")


class VirtualTerminal(MockTerminal):
    def __init__(self, market, snapshot, path=":memory:"):
        if snapshot["identity"] != IDENTITY:
            raise ValueError("Synthetic identity required")
        self.market = market
        super().__init__(path, snapshot)
        if self.snapshot()["identity"] != IDENTITY:
            super().close()
            raise ValueError("Invalid broker ledger")
        self.fill_limit = None
        self.fixed_equity = self.fixed_margin = Decimal(0)
        market.listeners.append(self.match)

    def stamp(self):
        return instant(self.market.at).strftime("%Y-%m-%d %H:%M:%S")

    def execute(self, frame):
        self.broker_time = self.stamp()
        if self.query(frame["command_id"]):
            return super().execute(frame)
        payload = frame["payload"]
        book = self.snapshot()
        order = next((o for o in book["orders"] if o["ticket"] == payload.get("ticket")), None)
        symbol = order["symbol"] if order else payload["symbol"]
        contract = next(i for i in book["instruments"] if i["symbol"] == symbol)
        check_order_grid(payload, contract)
        if not scheduled_open(instant(self.market.at), Calendar.NY17, gold=symbol == "XAUUSD"):
            raise ValueError("Market closed")
        if payload["action"] == "open" and Decimal(payload.get("sl", "0")) <= 0:
            raise ValueError("Missing stop")
        receipt = super().execute(frame)
        if payload["action"] == "close":
            snap = self.snapshot()
            closed = snap["history"][-1]
            q = snap["quotes"][symbol]
            buy = order["order_type"] == "buy"
            price = Decimal(q["bid" if buy else "ask"])
            rate = Decimal(contract["tick_value"]) / Decimal(contract["tick_size"])
            profit = (
                (1 if buy else -1)
                * (price - Decimal(order["open_price"]))
                * rate
                * Decimal(closed["lots"])
            )
            closed.update(close_price=str(price), close_time=self.stamp(), profit=amount(profit))
            receipt["evidence"]["order"] = closed
            for key in ("balance", "closed_net"):
                snap[key] = amount(Decimal(snap[key]) + Decimal(closed["profit"]))
            with self.db:
                self.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))
                self.db.execute(
                    "UPDATE facts SET body=? WHERE key=?",
                    (
                        canonical(dict(hash=frame["intent_hash"], receipt=receipt)),
                        frame["command_id"],
                    ),
                )
            self.match(symbol, Decimal(q["bid"]), Decimal(q["ask"]))
        return receipt

    def now_ms(self):
        return self.market.at

    def snapshot(self):
        snap = json.loads(
            self.db.execute("SELECT body FROM facts WHERE key='snapshot'").fetchone()[0]
        )
        snap.update(
            captured_at=self.market.at,
            broker_clock=self.market.at // 1000,
            quotes={k: dict(v) for k, v in self.market.quotes.items()},
        )
        return snap

    def match(self, symbol, bid, ask, *, value_only=False):
        snap = self.snapshot()
        contract = next(i for i in snap["instruments"] if i["symbol"] == symbol)
        rate = Decimal(contract["tick_value"]) / Decimal(contract["tick_size"])
        for order in list(snap["orders"]):
            if order["symbol"] != symbol:
                continue
            kind = order["order_type"]
            buy = kind.startswith("buy")
            if order["status"] == "pending":
                if value_only or self.fill_limit == 0:
                    continue
                price = ask if buy else bid
                diff = (price - Decimal(order["open_price"])) * (1 if buy else -1)
                if (diff if kind.endswith("_stop") else -diff) < 0:
                    continue
                order.update(
                    open_time=self.stamp(),
                    status="position",
                    order_type="buy" if buy else "sell",
                    open_price=str(price),
                )
                if self.fill_limit is not None:
                    self.fill_limit -= 1
                order.pop("gtc", None)
                order.pop("expiration", None)
            exit_price = bid if buy else ask
            sign = 1 if buy else -1
            profit = (
                sign * (exit_price - Decimal(order["open_price"])) * rate * Decimal(order["lots"])
            )
            order["profit"] = amount(profit)
            sl, tp = Decimal(order["sl"]), Decimal(order["tp"])
            if value_only:
                continue
            if (sl and sign * (exit_price - sl) <= 0) or (tp and sign * (exit_price - tp) >= 0):
                order.update(
                    status="closed",
                    close_price=str(exit_price),
                    close_time=self.stamp(),
                    broker_time=self.stamp(),
                )
                snap["history"].append(order)
                snap["orders"].remove(order)
                for key in ("balance", "closed_net"):
                    snap[key] = amount(Decimal(snap[key]) + Decimal(order["profit"]))
        floating = sum(Decimal(o["profit"]) for o in snap["orders"])
        snap["equity"] = amount(Decimal(snap["balance"]) + floating + self.fixed_equity)
        margin = sum(
            Decimal(o["lots"]) * Decimal(i["margin_per_lot"])
            for o in snap["orders"]
            for i in snap["instruments"]
            if i["symbol"] == o["symbol"] and o["status"] == "position"
        )
        snap["free_margin"] = amount(Decimal(snap["equity"]) - margin - self.fixed_margin)
        with self.db:
            self.db.execute("UPDATE facts SET body=? WHERE key='snapshot'", (canonical(snap),))

    def close(self):
        self.market.listeners.remove(self.match)
        super().close()
