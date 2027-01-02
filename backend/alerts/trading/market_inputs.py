"""Trusted adapter selection. Request payloads cannot install a market provider."""

from dataclasses import dataclass
from enum import Enum
from typing import Protocol


class HistoryPolicy(Enum):
    ACCOUNT = "account"
    STRICT = "strict"
    ESTIMATE = "estimate"


class MarketFeed(Protocol):
    at: int
    minutes: dict

    def closed(self, symbol, frame, at): ...
    def observation(self, revision, at): ...


@dataclass(frozen=True, slots=True)
class MarketInputs:
    feed: MarketFeed | None = None
    policy: HistoryPolicy = HistoryPolicy.ACCOUNT


ACCOUNT_MARKET = MarketInputs()


def market_inputs(db):
    market = db.info.get("oms_market") if db is not None else None
    if market is None:
        return ACCOUNT_MARKET
    if (
        not isinstance(market, MarketInputs)
        or market.feed is None
        or db.get_bind().dialect.name != "sqlite"
    ):
        raise RuntimeError("Isolated market requires a sandbox")
    return market
