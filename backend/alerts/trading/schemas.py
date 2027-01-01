"""Version-one contracts. Prices and quantities must be finite decimal strings."""

import re
from decimal import Decimal
from fractions import Fraction
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, model_validator

from ..capabilities.models import Input


def decimal_string(value):
    if not isinstance(value, str) or not re.fullmatch(r"-?\d{1,18}(\.\d{1,10})?", value):
        raise ValueError("Use a finite decimal string (at most 10 decimal places)")
    return value


Price = Annotated[str, BeforeValidator(decimal_string)]
Identifier = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.:-]+$")]


class Identity(Input):
    broker: str = Field(min_length=1, max_length=100)
    server: str = Field(min_length=1, max_length=100)
    login: str = Field(min_length=1, max_length=32, pattern=r"^\d+$")
    environment: Literal["demo", "live"]
    currency: Literal["USD", "CHF"]
    terminal_id: Identifier


class Instrument(Input):
    usd_contract_size: Price | None = None
    symbol: str = Field(min_length=1, max_length=32)
    version: Identifier
    tick_size: Price
    tick_value: Price
    lot_min: Price
    lot_step: Price
    lot_max: Price
    stop_distance: Price
    freeze_distance: Price
    margin_per_lot: Price
    trade_allowed: bool

    @model_validator(mode="after")
    def positive(self):
        if self.usd_contract_size is not None and (self.symbol != "BTCUSD" or Decimal(self.usd_contract_size) <= 0):
            raise ValueError("Expected a positive linear BTCUSD contract")
        for key in ("tick_size", "tick_value", "lot_min", "lot_step", "lot_max", "margin_per_lot"):
            if Decimal(getattr(self, key)) <= 0:
                raise ValueError(f"{key} must be positive")
        if min(Decimal(self.stop_distance), Decimal(self.freeze_distance)) < 0:
            raise ValueError("Distances cannot be negative")
        return self


class Quote(Input):
    bid: Price
    ask: Price
    observed_at: int = Field(ge=0)
    broker_time: str

    @model_validator(mode="after")
    def valid(self):
        if not 0 < Decimal(self.bid) <= Decimal(self.ask):
            raise ValueError("Invalid Bid/Ask")
        return self


OrderType = Literal["buy", "sell", "buy_limit", "sell_limit", "buy_stop", "sell_stop"]


class StopValuation(Input):
    tick_size: Price
    tick_value: Price
    observed_at: int = Field(ge=0)
    bid: Price
    ask: Price


class Order(Input):
    gtc: bool | None = Field(None, strict=True, exclude_if=lambda v:v is None)
    comment: str | None = None
    open_time: str | None = None
    close_time: str | None = None
    expiration: int | None = Field(default=None, ge=0)
    valuation: StopValuation | None = None
    ticket: Identifier
    symbol: str
    order_type: OrderType
    lots: Price
    open_price: Price
    sl: Price
    tp: Price
    status: Literal["pending", "position", "closed", "cancelled"]
    broker_time: str
    close_price: Price | None = None
    commission: Price = "0"
    swap: Price = "0"
    profit: Price = "0"


    @model_validator(mode="after")
    def verify_gtc(self):
        if self.gtc and (self.expiration is not None or self.status != "pending" or
                         self.order_type not in {"buy_limit","sell_limit","buy_stop","sell_stop"}):
            raise ValueError("长期挂单身份或期限不一致")
        return self


class CashOperation(Input):
    ticket: Identifier
    broker_time: int = Field(ge=0)
    amount: Price


class OpeningTape(Input):
    epoch: Identifier
    since: int = Field(gt=0)
    sequence: int = Field(ge=0)
    ticks: list[tuple[int, Price, Price]] = Field(max_length=256)
    bounded_market: bool = False
    tradable: list[Annotated[bool, Field(strict=True)]] | None = Field(None,max_length=256)

    @model_validator(mode="after")
    def validate_tape(self):
        if self.sequence < len(self.ticks) or (self.tradable is not None and len(self.tradable)!=len(self.ticks)):
            raise ValueError("Opening tape cursor or flags do not match observations")
        return self


class Snapshot(Input):
    pending_gtc_v1: bool = Field(False, strict=True)
    file_pending_gtc_v1: bool = Field(False, strict=True)
    ea_build: Identifier | None = None
    agent_build: Identifier | None = None
    trend_guard_v1: bool = False
    pending_modify_expiry_v1: bool = False
    opening_agent_v2: bool = False
    opening_tapes: dict[Identifier, OpeningTape] = Field(default_factory=dict, max_length=16)

    mt4_minutes: dict[Literal["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"],
                      Annotated[list[tuple[int, Price, Price, Price, Price]], Field(max_length=2880)]] = Field(default_factory=dict)
    btc_minutes: list[tuple[int, Price, Price, Price, Price]] = Field(default_factory=list, max_length=2880)
    broker_credit: Price | None = None
    closed_net: Price | None = None
    ticket_identity_v1: bool = False
    file_ticket_identity_v1: bool = False
    pending_fill_identity_v1: bool = False
    pending_expiry_v1: bool = False
    split_pending_expiry_v1: bool = False
    pending_expiry_receipt_v1: bool = False
    broker_clock: int | None = Field(default=None, ge=0)
    cash_operations: list[CashOperation] | None = None
    identity: Identity
    sequence: int = Field(gt=0)
    captured_at: int = Field(gt=0)
    ea_online: bool
    broker_online: bool
    trading_allowed: bool
    balance: Price
    equity: Price
    free_margin: Price
    instruments: list[Instrument] = Field(max_length=1000)
    quotes: dict[str, Quote]
    usd_chf_quote: Quote | None = None
    orders: list[Order] = Field(max_length=10000)
    history: list[Order] = Field(max_length=10000)
    history_from: str | None
    history_truncated: bool
    complete: bool
    errors: list[str] = Field(default_factory=list, max_length=100)


class Action(Input):
    gtc: bool | None = Field(None, strict=True, exclude_if=lambda v:v is None)
    action: Literal["open", "modify", "cancel", "close"]
    symbol: Literal["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"]
    rule_version: Identifier
    order_type: OrderType | None = None
    ticket: Identifier | None = None
    expected_expiration: int | None = Field(None, gt=0, strict=True, exclude_if=lambda v:v is None)
    expected_identity: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expected_order_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    position_step: str | None = Field(default=None, max_length=40)
    original_fraction: Price | Literal["1/3", "2/3"] | None = None
    close_remaining: bool = False
    small_share_policy: Literal["skip_entry", "close_remaining"] = "skip_entry"
    lots: Price | None = None
    price: Price | None = None
    sl: Price | None = None
    tp: Price | None = None
    sizing: Literal["fixed_lots_v1", "risk_budget_usd_v1"] = "fixed_lots_v1"
    pending_until: int | None = Field(default=None, gt=0)
    entry_policy: Literal["fixed_v1", "candle_capture_v1", "candle_capture_v2"] = "fixed_v1"
    protection_policy: Literal["bounded_risk_v1", "explicit_clear_sl_demo_v1"] = "bounded_risk_v1"
    sl_policy: Literal["fixed_v1", "entry_break_even_v1", "confirmed_trail_v1"] = "fixed_v1"
    max_spread: Price
    max_deviation: Price
    max_loss_usd: Price

    @model_validator(mode="after")
    def shape(self):
        if self.gtc is False or self.gtc and (self.expected_expiration or self.pending_until or not (
            (self.action == "open" and self.order_type in {"buy_limit","sell_limit","buy_stop","sell_stop"})
            or (self.action == "modify" and self.ticket and self.price and not self.order_type and not self.lots and self.sl is None and self.tp is None)
        )):
            raise ValueError("长期有效仅支持挂单或挂单改价")
        if self.expected_expiration is not None and (self.action != "modify" or not self.ticket
                or not self.price or self.expected_expiration % 1000):
            raise ValueError("Only ticket repricing accepts an exact native expiry")
        if any(Decimal(getattr(self, f)) <= 0 for f in ("max_spread", "max_deviation", "max_loss_usd")):
            raise ValueError("Explicit positive spread, deviation and risk limits required")
        if self.pending_until is not None and (self.action != "open" or self.order_type not in {
                "buy_limit", "sell_limit", "buy_stop", "sell_stop"}):
            raise ValueError("Native deadline requires a pending entry")
        if self.action == "open":
            if not self.order_type or self.ticket or self.lots is None:
                raise ValueError("Opening needs an order type and quantity limit")
            if self.entry_policy == "candle_capture_v2":
                if self.order_type not in {"sell_stop", "buy_stop"} or self.price is not None or self.sl is not None:
                    raise ValueError("Dynamic capture requires a computed protected target")
            elif self.entry_policy == "candle_capture_v1":
                if (self.order_type != "sell_stop" or self.price is not None or self.sl is not None or
                        self.sizing != "risk_budget_usd_v1"):
                    raise ValueError("Candle capture requires a risk-sized sell stop with computed prices")
            elif self.price is None or self.sl is None or Decimal(self.sl) <= 0:
                raise ValueError("Opening needs a reference price and initial protective SL")
        elif not self.position_step and (not self.ticket or not self.expected_order_hash):
            raise ValueError("Ticket and expected_order_hash required")
        if self.position_step and (self.ticket or self.expected_order_hash or self.action not in {"close", "modify", "cancel"}):
            raise ValueError("Managed position references cannot supply a ticket or open/cancel action")
        if self.original_fraction is not None and (self.action != "close" or not self.position_step or
                                                   not 0 < Fraction(self.original_fraction) <= 1):
            raise ValueError("Original fraction is only valid for a managed close, in (0,1]")
        if self.small_share_policy != "skip_entry" and self.original_fraction is None:
            raise ValueError("A fallback applies only to a fractional exit")
        if self.close_remaining and (self.action != "close" or not self.position_step or
                                     self.original_fraction is not None or self.lots is not None):
            raise ValueError("A remainder exit must refer only to the verified position")
        if (self.action == "close" and not self.position_step and self.lots is None):
            raise ValueError("Closing needs explicit lots")
        if self.protection_policy == "explicit_clear_sl_demo_v1" and (self.action != "modify" or self.sl != "0"):
            raise ValueError("Explicit unprotected demo policy only allows a reviewed SL clear")
        if self.sizing != "fixed_lots_v1" and self.action != "open":
            raise ValueError("Risk sizing only applies to entry")
        if self.sl_policy != "fixed_v1" and (self.action != "modify" or not self.position_step or self.sl is not None):
            raise ValueError("Break-even needs a managed modify without a fixed SL")
        if self.action == "modify" and self.sl_policy == "fixed_v1" and not ({"sl", "tp", "price"} & self.model_fields_set):
            raise ValueError("Modification is empty")
        return self


class CompositeATR(Input):
    composite_id: Identifier
    revision_id: Identifier
    history_version_id: Identifier | None = None
    mapping_id: Identifier | None = None
    calendar: Literal["utc", "ny17"]
    boundary: Price
    direction: Literal["above", "below"]
    multiplier: Literal["0.3"] = "0.3"
    period: Literal[14] = 14
    stop_buffer: Price = "0"
    root_policy: Literal["fixed_sl_v1", "submit_observed_h4_demo_v1"] = "fixed_sl_v1"
    input_policy: Literal["observed_valid_bars_v1"] = "observed_valid_bars_v1"


class CaptureOffset(Input):
    enabled: bool = Field(strict=True)
    period: int | None = Field(default=None, ge=2, le=200, strict=True, exclude_if=lambda v:v is None)
    multiplier: Price | None = Field(default=None, exclude_if=lambda v:v is None)

    @model_validator(mode="after")
    def complete(self):
        if self.enabled:
            if not self.period or not self.multiplier or Decimal(self.multiplier) <= 0:
                raise ValueError("回撤入场需要有效的 ATR 周期和正倍数")
        elif self.model_fields_set != {"enabled"}:
            raise ValueError("关闭偏移后不能提交额外参数")
        return self


class CandleCapture(Input):
    entry_offset_v1: CaptureOffset | None = Field(default=None, exclude_if=lambda v:v is None)
    trigger: Literal["intrabar", "close"] = "intrabar"
    protect_fill: bool = Field(default=False, strict=True)
    composite_id: Identifier
    revision_id: Identifier
    history_version_id: Identifier | None = None
    mapping_id: Identifier | None = None
    calendar: Literal["utc", "utc0", "ny17"]
    timeframe: Literal["M1", "H1", "H4", "D1"]
    period: Literal[14] = 14
    multiplier: Literal["0.3"] = "0.3"
    max_chase_atr: Price

    @model_validator(mode="after")
    def bounded_chase(self):
        opt = self.entry_offset_v1
        if opt and self.composite_id.startswith("mt4-btc:"):
            raise ValueError("当前来源仅支持原回撤参数")
        if opt and opt.enabled and self.timeframe=="M1" and opt.period!=14:
            raise ValueError("模拟 M1 只支持 ATR14")
        if Decimal(self.max_chase_atr) <= 0:
            raise ValueError("A positive maximum chase distance in ATR units is required")
        return self


class DrawingExit(Input):
    alert_id: Identifier
    version: int = Field(gt=0)
    mode: Literal["close", "intrabar"]


class ExitCandleSource(Input):
    composite_id: Identifier
    revision_id: Identifier
    calendar: Literal["utc0", "ny17"]
    timeframe: Literal["H4", "D1"]


class ExitLinePoint(Input):
    start: int = Field(ge=0)
    field: Literal["open", "high", "low", "close", "price"]
    price: Price


class CandleInitialStopV1(Input):
    kind: Literal["candle"]
    timeframe: Literal["M1", "H1", "H4", "D1"]
    shift: int = Field(ge=0, le=3, strict=True)
    atr_period: int = Field(ge=2, le=200, strict=True)
    atr_multiple: Price
    minimum_distance: Price | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def limits(self):
        if Decimal(self.atr_multiple) < 0 or (
            self.minimum_distance is not None and Decimal(self.minimum_distance) <= 0
        ):
            raise ValueError("ATR 倍数不能为负，最小止损距离须为正")
        if self.timeframe == "M1" and self.atr_period != 14 and Decimal(self.atr_multiple):
            raise ValueError("模拟 M1 只支持 ATR14")
        return self


class CandleIntent(Action):
    """Plan only. Never accepted by Action or the broker command interface."""
    entry_policy: Literal["candle_initial_v1"]
    action: Literal["open"]
    order_type: OrderType
    price: Price
    lots: Price
    sl: None = None

    @model_validator(mode="after")
    def shape(self):
        if self.ticket or self.position_step or self.expected_identity or self.expected_order_hash or (
            self.sl_policy != "fixed_v1" or self.protection_policy != "bounded_risk_v1"
            or self.close_remaining or self.original_fraction or self.small_share_policy != "skip_entry"
            or self.pending_until or min(map(Decimal, (self.price, self.lots, self.max_spread,
                self.max_deviation, self.max_loss_usd))) <= 0
        ):
            raise ValueError("K 线止损只能用于独立入场计划")
        return self


class StopProtection(Input):
    atr_period: int | None = Field(default=None, ge=2, le=200, strict=True, exclude_if=lambda v:v is None)
    mode: Literal["lock", "cost", "candle", "distance"]
    start: Literal["immediate", "r", "above", "below"] = "immediate"
    lock_r: Price | None = None
    distance: Price | None = None
    offset: int = Field(default=0, ge=0, le=3)
    atr: Price | None = None
    once_at: int | None = Field(default=None, ge=1, le=120)

    @model_validator(mode="after")
    def compatible(self):
        for mode, amount in (("lock", self.lock_r), ("distance", self.distance)):
            if (self.mode == mode) != (amount is not None) or amount is not None and Decimal(amount) <= 0:
                raise ValueError("Expected one positive stop parameter")
        if self.mode != "candle" and (self.offset or self.atr is not None or self.once_at):
            raise ValueError("Reference bars require candle protection")
        if self.atr_period and (self.mode != "candle" or not self.atr):
            raise ValueError("只有 K 线止损缓冲允许指定 ATR 周期")
        if self.atr is not None and Decimal(self.atr) <= 0:
            raise ValueError("ATR buffer must be positive")
        if self.mode in {"lock", "cost"} and self.start == "immediate":
            raise ValueError("Choose a price or R threshold")
        if self.once_at and self.start != "immediate":
            raise ValueError("Count closes from the actual fill")
        return self


class Boundary(Input):
    basis: Literal["trend", "sma9_v1", "price"]
    direction: Literal["above", "below"]
    confirmation: Literal["touch", "cross", "close", "retest"]
    price: Price | None = None
    retest_bars: int = Field(default=3, ge=1, le=12)
    stop: Literal["entry", "fixed", "lock"] | None = None
    target: Price | None = None

    @model_validator(mode="after")
    def valid(self):
        if (self.basis == "price") != (self.price is not None) or (self.price and Decimal(self.price)<=0):
            raise ValueError("Only price boundaries accept a positive price")
        if (self.stop in {"fixed","lock"}) != (self.target is not None) or (self.target and Decimal(self.target)<=0):
            raise ValueError("Expected positive stop target")
        if self.basis == "sma9_v1" and self.confirmation not in {"touch","close"}:
            raise ValueError("Unsupported indicator purpose")
        if self.basis == "price" and self.confirmation != "close":
            raise ValueError("Only confirmed prices require a candle")
        return self


class OnceCandleSource(ExitCandleSource):
    timeframe: Literal["M1","H1"]


class ManagedExitTrigger(Input):
    drawdown_r: Price | None = Field(default=None, exclude_if=lambda v:v is None)
    boundary: Boundary | None = Field(default=None, exclude_if=lambda v:v is None)
    protection: StopProtection | None = Field(default=None, exclude_if=lambda v: v is None)
    candle: ExitCandleSource | OnceCandleSource | None = None

    @model_validator(mode="after")
    def short_once_only(self):
        if isinstance(self.candle, OnceCandleSource):
            policy = self.protection
            if (not policy or policy.mode != "candle" or not policy.once_at
                    or self.candle.timeframe=="M1" and policy.atr_period not in (None,14)):
                raise ValueError("短周期仅支持 K 线一次保护，模拟 M1 只支持 ATR14")
        return self

    execute_at: int | None = Field(default=None, gt=0)
    after_bars: int | None = Field(default=None, ge=1, le=120)
    below_r: Price | None = None
    points: list[ExitLinePoint] = Field(default_factory=list, max_length=2)
    window_minutes: int = Field(default=30, ge=1, le=1440)


class OffsetEvidence(Input):
    algorithm: str = Field(min_length=1, max_length=160)
    run_id: str = Field(min_length=1, max_length=256)
    input_revision: int = Field(ge=0)
    end: int = Field(gt=0)
    period: int = Field(ge=2, le=200)
    candle_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class FrozenOffset(Input):
    evidence: OffsetEvidence | None = Field(default=None, exclude_if=lambda v: v is None)
    start: int = Field(ge=0)
    atr: str = Field(max_length=64)
    history_revision: str = Field(max_length=128)


class OffsetSource(ExitCandleSource):
    calendar: Literal["utc", "utc0", "ny17"]
    history_version_id: Identifier | None = None
    mapping_id: Identifier | None = None


class ExitOffset(Input):
    base: Price
    multiplier: Price
    timeframe: Literal["H4", "D1"]
    reference: FrozenOffset | None = None

    @model_validator(mode="after")
    def positive(self):
        if Decimal(self.base) <= 0 or Decimal(self.multiplier) <= 0:
            raise ValueError("Exit level and ATR multiplier must be positive")
        return self


class EntryQuality(Input):
    # Created by the server during binding. Any client copy is discarded.
    policy: Literal["anchor_scope_v1", "confirmed_gaps_v1", "unverified"]
    plan_id: Identifier
    policy_hash: Identifier
    calendar_hash: Identifier | None = None
    anchor_distance: int | None = Field(None, ge=1)
    basis_hash: Identifier | None = None
    reason: Identifier | None = None
    bar_start: int | None = None


class TrendInvalidation(Input):
    price: Price
    direction: Literal["above", "below"]
    confirmation: Literal["touch", "close"]
    timeframe: Literal["H1", "H4", "D1"] | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def check_level(self):
        if Decimal(self.price) <= 0 or (self.confirmation == "close") != bool(self.timeframe):
            raise ValueError("失效价必须为正，仅收盘确认需要周期")
        return self


class TrendPending(Input):
    missed: Literal["wait", "end", "chase"]
    max_chase_r: Price | None = Field(default=None, exclude_if=lambda v: v is None)
    window_minutes: int | None = Field(default=None, strict=True, ge=1, le=60, exclude_if=lambda v: v is None)
    invalidation: TrendInvalidation | None = Field(default=None, exclude_if=lambda v: v is None)

    @model_validator(mode="after")
    def check_chase(self):
        if self.missed == "chase":
            if not self.window_minutes or Decimal(self.max_chase_r or "0") <= 0:
                raise ValueError("请指定追入窗口和最大追入 R")
        elif self.max_chase_r is not None or self.window_minutes is not None:
            raise ValueError("未选择追入时不能携带追入参数")
        return self


class PriceSignal(Input):
    trend_pending_v1: TrendPending | None = Field(default=None, exclude_if=lambda v: v is None)
    offset_atr_period: int | None = Field(default=None, ge=2, le=200, strict=True, exclude_if=lambda v:v is None)
    quality: EntryQuality | None = None
    basis: Literal["price", "trend", "sma20_v1"] = "price"
    points: list[ExitLinePoint] = Field(default_factory=list, max_length=2)
    reference: FrozenOffset | None = None
    composite_id: Identifier
    revision_id: Identifier
    history_version_id: Identifier | None = None
    mapping_id: Identifier | None = None
    timeframe: Literal["M1", "H1", "H4", "D1"]
    calendar: Literal["utc0", "ny17", "utc"]
    direction: Literal["above", "below"]
    max_chase_atr: Price = "0.3"
    window_minutes: int = Field(default=5, ge=1, le=60)
    multiplier: Price | None = None
    base: Price | None = None

    @model_validator(mode="after")
    def positive(self):
        if self.trend_pending_v1 and (
            self.basis != "trend" or self.quality or self.reference or self.max_chase_atr != "0.3"
            or self.window_minutes != 5 or self.composite_id.startswith("mt4-btc:")
        ):
            raise ValueError("滚动挂单仅支持独立趋势线规则")
        if self.offset_atr_period is not None:
            if not self.multiplier:
                raise ValueError("ATR period requires a price offset")
            if self.offset_atr_period != 14 and (self.timeframe == "M1" or self.composite_id.startswith("mt4-btc:")):
                raise ValueError("该行情组合目前只支持 ATR14")
        if self.reference and (self.multiplier is None or self.basis != "price"):
            raise ValueError("Only ATR offsets allow a frozen reference")
        if (self.basis == "price") != (self.base is not None) or (self.basis == "sma20_v1" and self.multiplier):
            raise ValueError("Invalid base or ATR offset for this entry mode")
        if (self.basis == "trend") != bool(self.points) or (self.points and (len(self.points) != 2
                or self.points[0].start >= self.points[1].start or any(Decimal(p.price) <= 0 for p in self.points))):
            raise ValueError("Expected two ordered trend anchors")
        if any(Decimal(x) <= 0 for x in (self.base or "1", self.max_chase_atr, self.multiplier or "1")):
            raise ValueError("Price, chase and offset must be positive")
        return self


class MarketBinding(Input):
    composite_id: Identifier
    revision_id: Identifier
    calendar: Literal["utc", "utc0", "ny17"]
    history_version_id: Identifier
    mapping_id: Identifier | None = None


class ScaleReversal(Input):
    timeframe: Literal["M1", "H1", "H4", "D1"] = "H4"
    confirmation: Literal["intrabar", "close"] = "close"
    catch_up: bool = Field(default=False, strict=True)
    distance: Price
    unit: Literal["r", "price"] = "r"
    ratio: Price

    @model_validator(mode="after")
    def check(self):
        if min(Decimal(self.distance), Decimal(self.ratio)) <= 0 or self.catch_up and self.confirmation != "intrabar":
            raise ValueError("请设置正启动距离、首仓比例，只有盘中突破可补入")
        return self


class ScalePolicy(Input):
    parts: int | None = Field(None, ge=1, le=10, strict=True, exclude_if=lambda v:v is None)
    initial_stop_v1: CandleInitialStopV1 | None = Field(default=None, exclude_if=lambda v:v is None)
    version: Literal["scale_v1"]
    once: ScaleReversal | None = None
    daily: Literal["breakout", "limit"] | None = None
    offset: Price = "0.3"
    fraction: Price = "0.5"
    repeat: Literal["M1", "H1", "H4", "D1"] | None = None
    ladder: list[Price] = Field(default_factory=list, max_length=29)
    spacing: Price | None = None
    stop_at: Price | None = None
    total_lots: Price
    fixed_sl: Price | None = None
    cancellation: Literal[True]
    protect: list[Identifier] = Field(default_factory=list, max_length=20)
    flatten: list[Identifier] = Field(default_factory=list, max_length=20)

    def require_pending(self):
        if self.repeat or self.once and (self.once.confirmation != "intrabar" or self.once.catch_up):
            raise ValueError("仅支持每日挂单或盘中突破挂单加仓，禁止市价补入")

    @model_validator(mode="after")
    def check(self):
        if self.parts:
            self.require_pending()
        if self.fixed_sl and self.initial_stop_v1:
            raise ValueError("请选择一种加仓止损方式")
        long_term = bool(self.daily or self.repeat)
        if not long_term and not self.once:
            raise ValueError("请选择加仓方式")
        if long_term != bool(self.ladder) or long_term != bool(self.spacing and self.stop_at):
            raise ValueError("长期加仓需要档位、最小间距和停止价")
        if not long_term and (self.spacing or self.stop_at):
            raise ValueError("仅长期加仓使用间距和停止价")
        if (Decimal(self.offset) < 0 or not 0 <= Decimal(self.fraction) <= 1
                or any(Decimal(v) <= 0 for v in [self.total_lots, *self.ladder, self.spacing,
                                                self.stop_at, self.fixed_sl] if v is not None)):
            raise ValueError("请核对加仓手数、价格和回撤比例")
        if len(set(self.protect+self.flatten)) != len(self.protect+self.flatten):
            raise ValueError("请勿重复授权同一规则")
        return self


class ScaleIntent(Action):
    """An approved formula, never accepted by the direct order API."""
    entry_policy: Literal["scale_v1"]
    action: Literal["open"]
    order_type: Literal["buy", "sell"]

    @model_validator(mode="after")
    def shape(self):
        if self.model_fields_set - {"entry_policy","action","order_type","symbol","rule_version",
                                    "max_spread","max_deviation","max_loss_usd"} and any(
                getattr(self, name) != field.default for name, field in type(self).model_fields.items()
                if not field.is_required()):
            raise ValueError("加仓价格、数量和初始止损只能由已批准的公式提供")
        if any(Decimal(v) <= 0 for v in (self.max_spread,self.max_deviation,self.max_loss_usd)):
            raise ValueError("请设置加仓执行限制")
        return self


class Condition(Input):
    scale: ScalePolicy | None = Field(default=None, exclude_if=lambda v: v is None)
    market: MarketBinding | None = None
    signal: PriceSignal | None = None
    kind: Literal["scale_v1", "price_signal", "at_or_above", "at_or_below", "immediate", "cross_above", "cross_below", "expiry", "drawing_cross", "candle_capture",
                  "close_above", "close_below", "at_time", "after_bars", "line_above", "line_below", "net_profit", "drawdown_r", "trail_after_r", "protection_v1", "boundary_v1"] = "immediate"
    # Execution quotes are a distinct, explicitly approved rule version.
    source: Literal["scale_v1", "price_signal_v1", "mt4_exit_v1", "mt4_bid_v1", "mt4_r_v1", "composite_atr03_h4_v1", "chart_alert_v1", "candle_capture_v1",
                    "managed_exit_v1"] = "mt4_bid_v1"
    drawing: DrawingExit | None = None
    dynamic: CompositeATR | None = None
    capture: CandleCapture | None = None
    managed_exit: ManagedExitTrigger | None = None
    threshold: Price | None = None

    @model_validator(mode="after")
    def threshold_required(self):
        if (self.kind == "scale_v1") != bool(self.scale) or (self.source == "scale_v1") != bool(self.scale):
            raise ValueError("Expected a versioned scale-in formula")
        if self.scale and self.threshold is not None:
            raise ValueError("加仓触发价由自建行情计算")
        if self.market and self.kind not in {"scale_v1", "drawdown_r", "boundary_v1", "protection_v1", "at_or_above", "at_or_below", "trail_after_r"}:
            raise ValueError("Unexpected market binding")
        if (self.kind == "price_signal") != bool(self.signal) or (self.source == "price_signal_v1") != bool(self.signal):
            raise ValueError("Expected versioned price signal")
        if self.signal and self.threshold is not None:
            raise ValueError("Signal threshold is calculated by the server")
        managed = self.kind in {"drawdown_r", "close_above", "close_below", "at_time", "after_bars", "line_above", "line_below", "net_profit", "trail_after_r", "protection_v1", "boundary_v1"}
        if managed != (self.source == "managed_exit_v1") or managed != (self.managed_exit is not None):
            raise ValueError("Managed exits require an explicit versioned trigger")
        if self.managed_exit:
            trigger = self.managed_exit
            if (self.kind == "drawdown_r") != (trigger.drawdown_r is not None):
                raise ValueError("Expected drawdown distance")
            if trigger.drawdown_r is not None and (not self.threshold or
                    not 0 < Decimal(trigger.drawdown_r) < Decimal(self.threshold)):
                raise ValueError("Drawdown distance must be positive and below the activation multiple")
            if (self.kind == "boundary_v1") != bool(trigger.boundary):
                raise ValueError("Expected explicit boundary")
            if trigger.boundary and trigger.window_minutes != 30:
                raise ValueError("Boundary execution window is fixed")
            policy = trigger.protection
            if (self.kind == "protection_v1") != bool(policy):
                raise ValueError("Protection requires its versioned policy")
            if policy:
                if (bool(trigger.candle) != (policy.mode == "candle") or trigger.points or trigger.execute_at
                        or trigger.after_bars or trigger.below_r is not None or trigger.window_minutes != 30):
                    raise ValueError("Invalid stop trigger")
                if (policy.start == "immediate") != (self.threshold is None) or (
                        self.threshold is not None and Decimal(self.threshold) <= 0):
                    raise ValueError("Invalid protection threshold")
                if policy.lock_r and policy.start == "r" and Decimal(policy.lock_r) >= Decimal(self.threshold):
                    raise ValueError("Lock must be below activation R")
            elif (bool(trigger.candle) != (self.kind not in {"at_time", "net_profit", "drawdown_r"})
                    or bool(trigger.execute_at) != (self.kind == "at_time")
                    or bool(trigger.after_bars) != (self.kind == "after_bars")
                    or (trigger.below_r is not None and self.kind != "after_bars")):
                raise ValueError("Trigger fields must match the managed exit condition")
            line = self.kind in {"line_above", "line_below"} or bool(trigger.boundary and trigger.boundary.basis=="trend")
            if line != bool(trigger.points) or (line and (len(trigger.points) != 2
                    or trigger.points[0].start >= trigger.points[1].start
                    or any(Decimal(p.price) <= 0 for p in trigger.points))):
                raise ValueError("A trend line requires two ordered, distinct, positive-price anchors")
            level = bool(policy and policy.start != "immediate") or self.kind in {"close_above", "close_below", "net_profit", "drawdown_r", "trail_after_r"}
            if level != (self.threshold is not None) or (level and Decimal(self.threshold) <= 0):
                raise ValueError("A positive threshold is required for a close level or net profit")
        if self.kind in {"at_or_above", "at_or_below"}:
            if self.source not in {"mt4_exit_v1", "mt4_r_v1"} or not self.threshold or Decimal(self.threshold) <= 0:
                raise ValueError("A positive exit level or R multiple is required")
        elif self.source == "mt4_exit_v1":
            raise ValueError("Exit quotes require a level condition")
        if (self.kind == "drawing_cross") != (self.drawing is not None):
            raise ValueError("Drawing exit requires a versioned alert and crossing mode")
        if self.drawing and (self.threshold is not None or self.source != "chart_alert_v1"):
            raise ValueError("Drawing crossing uses its pinned chart alert only")
        if self.source == "chart_alert_v1" and not self.drawing:
            raise ValueError("Chart alert source requires a drawing")
        if (self.source == "composite_atr03_h4_v1") != (self.dynamic is not None):
            raise ValueError("Dynamic source requires its explicit self-built binding")
        if (self.source == "candle_capture_v1") != (self.capture is not None):
            raise ValueError("Candle capture source requires its explicit self-built binding")
        if self.capture and self.kind != "candle_capture":
            raise ValueError("Candle capture source requires the capture condition")
        if self.kind == "candle_capture" and self.source != "candle_capture_v1":
            raise ValueError("Candle capture condition requires its versioned source")
        if self.dynamic and self.kind not in {"cross_above", "cross_below"}:
            raise ValueError("Dynamic conditions require a crossing")
        if self.kind in {"cross_above", "cross_below"} and not self.dynamic and (self.threshold is None or Decimal(self.threshold) <= 0):
            raise ValueError("Crossing requires a positive threshold")
        return self


class Step(Input):
    cancel_entry_remainder: bool = Field(default=False, strict=True, exclude_if=lambda v: not v)
    exit_offset: ExitOffset | None = Field(default=None, exclude_if=lambda v:v is None)
    # Presence opts into persistent, sample-timed exit observations.
    exit_window_seconds: int | None = Field(default=None, ge=1, le=86400, strict=True, exclude_if=lambda v: v is None)
    portions: int | None = Field(default=None, ge=2, le=10, exclude_if=lambda v: v is None)
    defensive: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    requires_break_even: bool = False
    module: Literal["entry", "protection", "add", "exit"] | None = None
    rule_id: Identifier | None = None
    trigger: Identifier | None = None
    targets: list[Identifier] = Field(default_factory=list, max_length=30)
    exit_scope: Literal["selected_positions"] | None = None
    target_lots: dict[Identifier, Price] = Field(default_factory=dict, max_length=30)
    retain_broker_tp: bool = False
    priority: int = Field(default=0, ge=0, le=100)
    occurrences: Literal[1] = 1
    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    after: str | None = None
    condition: Condition = Field(default_factory=Condition)
    initial_stop_v1: CandleInitialStopV1 | None = Field(default=None, exclude_if=lambda v:v is None)
    capture_fixed_sl: Price | None = Field(default=None, exclude_if=lambda v:v is None)
    stop_source: MarketBinding | None = Field(default=None, exclude_if=lambda v:v is None)
    intent: Action | ScaleIntent | CandleIntent

    @model_validator(mode="after")
    def scale_step(self):
        capture = self.condition.capture and self.intent.entry_policy == "candle_capture_v2"
        if self.capture_fixed_sl is not None and (not capture or self.initial_stop_v1 or Decimal(self.capture_fixed_sl)<=0):
            raise ValueError("固定捕捉止损与 K 线止损不能同时使用")
        if self.stop_source and not self.initial_stop_v1:
            raise ValueError("止损行情缺少规则")
        if not capture and bool(self.initial_stop_v1) != isinstance(self.intent, CandleIntent):
            raise ValueError("初始止损与入场方式不匹配")
        if bool(self.condition.scale) != isinstance(self.intent, ScaleIntent):
            raise ValueError("加仓公式和操作不匹配")
        if self.condition.scale and (self.module != "add" or self.targets or self.after
                                     or self.portions or self.exit_scope or self.exit_window_seconds):
            raise ValueError("新版加仓只适用于独立加仓规则")
        return self


class PositionBinding(Input):
    ticket: Identifier
    expected_order_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    symbol: Identifier


class ExternalBinding(PositionBinding):
    lots_basis: Literal["adoption"]
    risk_basis: Literal["adoption", "specified", "unknown"]
    original_sl: Price | None = None

    @model_validator(mode="after")
    def explicit_basis(self):
        if (self.risk_basis == "specified") != (self.original_sl is not None):
            raise ValueError("A specified risk basis requires an explicit original SL")
        return self


class Takeover(Input):
    plan_id: Identifier
    version: int = Field(gt=0)
    generation: int = Field(gt=0)


class TemplateSource(Input):
    instances: list[list[Identifier]] = Field(default_factory=list, max_length=30)
    template_id: Identifier
    version: int = Field(gt=0)


class ManagementRule(Input):
    exit_offset: ExitOffset | None = Field(default=None, exclude_if=lambda v:v is None)
    exit_window_seconds: int | None = Field(default=None, ge=1, le=86400, strict=True, exclude_if=lambda v: v is None)
    # Absence preserves legacy per-holding drafts. The key links one group to its executable step.
    group: bool | None = Field(default=None, strict=True, exclude_if=lambda v: v is None)
    group_key: str | None = Field(default=None, max_length=40, pattern=r"^[A-Za-z0-9_-]+$", exclude_if=lambda v: v is None)
    portions: int | None = Field(default=None, ge=2, le=10, exclude_if=lambda v:v is None)
    defensive: Literal[True] | None = Field(default=None, exclude_if=lambda v:v is None)
    unit: Literal["r", "above", "below"] | None = None
    value: Price | None = None
    action: Literal["be", "stop", "part", "fixed", "all", "broker_tp", "trail", "portion", "third"]
    percent: str = ""
    stop: Price | None = None
    tp: Price | None = None
    lots: Price | None = None
    managed_kind: Literal["drawdown_r", "close_above", "close_below", "at_time", "after_bars", "line_above", "line_below", "net_profit", "trail_after_r", "protection_v1", "boundary_v1"] | None = None
    managed_exit: ManagedExitTrigger | None = None

    @model_validator(mode="after")
    def valid_action(self):
        if bool(self.group) != bool(self.group_key):
            raise ValueError("A shared management rule requires its own group key")
        if self.group and self.action not in {"part", "fixed", "all", "portion", "third"}:
            raise ValueError("Group scope requires an exit")
        if self.group is False and (self.portions or self.managed_kind == "net_profit"):
            raise ValueError("Shared portions and net profit require a group")
        if (self.managed_kind or self.managed_exit):
            stop = bool(self.managed_exit and self.managed_exit.boundary and self.managed_exit.boundary.stop)
            if (self.action == "trail") != (self.managed_kind in {"trail_after_r", "protection_v1"} or stop) or self.action not in {"part", "fixed", "all", "trail", "portion", "third"}:
                raise ValueError("Managed exit conditions require a close action")
            Condition(kind=self.managed_kind, source="managed_exit_v1", managed_exit=self.managed_exit,
                      threshold=self.value)
        elif self.action != "broker_tp" and (not self.unit or self.value is None or Decimal(self.value) <= 0):
            raise ValueError("Management threshold must be positive")
        if (self.action == "portion") != bool(self.portions):
            raise ValueError("Expected shared count")
        if self.action == "stop" and (self.stop is None or Decimal(self.stop) <= 0):
            raise ValueError("Protective stop must be positive")
        if self.action == "broker_tp" and (self.tp is None or Decimal(self.tp) <= 0):
            raise ValueError("Broker take profit must be positive")
        if self.action == "fixed" and (self.lots is None or Decimal(self.lots) <= 0):
            raise ValueError("Fixed exit quantity must be positive")
        if self.action == "part" and not re.fullmatch(r"[1-9][0-9]?", self.percent):
            raise ValueError("Partial exit must close 1–99 percent")
        return self


class ManagementRules(Input):
    symbol: Literal["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"]
    side: Literal["buy", "sell"]
    hours: int = Field(ge=1, le=8760)
    rules: list[ManagementRule] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def valid_exits(self):
        keys = [rule.group_key for rule in self.rules if rule.group]
        if len(keys) != len(set(keys)):
            raise ValueError("Group rule keys must be unique")
        exits = [rule for rule in self.rules if rule.action in {"part", "fixed", "all"}]
        if sum(int(rule.percent) for rule in exits if rule.action == "part") > 100:
            raise ValueError("Partial exits cannot exceed 100 percent of the original position")
        return self


def draft_keys(value, keys):
    if not isinstance(value, dict) or value.keys() - set(keys.split()):
        raise ValueError("Invalid editor fields")


def draft_scalars(obj, nested=()):
    if any(v is not None and not isinstance(v, (str, bool, int))
           for k, v in obj.items() if k not in nested):
        raise ValueError("Invalid editor field type")


def check_editor_shapes(draft):
    for rule in draft.rules:
        draft_keys(rule, "exit_window_seconds exit_offset group_key templateFrame portions defensive cancel_entry_remainder "
                   "unit value action percent stop tp lots afterEntry managed_kind managed_exit "
                   "retain_broker_tp targetTicket targetLabel group triggerTicket groupTickets targetLots")
        draft_scalars(rule, ("managed_exit", "exit_offset", "groupTickets", "targetLots"))
        tickets = rule.get("groupTickets", [])
        lots = rule.get("targetLots", {})
        if (not isinstance(tickets, list) or not all(isinstance(t, str) for t in tickets)
                or not isinstance(lots, dict) or not all(isinstance(v, str) for v in lots.values())):
            raise ValueError("Invalid position selection")
        if not isinstance(rule.get("action"), str):
            raise ValueError("Invalid draft action")
        if rule.get("managed_exit") is not None:
            ManagedExitTrigger.model_validate(rule["managed_exit"])
        if rule.get("exit_offset") is not None:
            draft_keys(rule["exit_offset"], " ".join(ExitOffset.model_fields))
    if draft.scale is not None:
        draft_keys(draft.scale, "policy maximum coverStops coverAll templateFrame curve threshold unit "
                   "lots stop limit until deadline closeR exitMode sizing protection")
        draft_scalars(draft.scale, ("curve", "policy"))
        if draft.scale.get("curve") is not None:
            ManagedExitTrigger.model_validate(draft.scale["curve"])
        policy = draft.scale.get("policy")
        if policy is not None:
            draft_keys(policy, " ".join(ScalePolicy.model_fields))
            if policy.get("initial_stop_v1"):
                StopDraft.model_validate(policy["initial_stop_v1"])
            draft_scalars(policy, ("initial_stop_v1", "once", "ladder", "protect", "flatten"))
            if policy.get("once") is not None:
                draft_keys(policy["once"], " ".join(ScaleReversal.model_fields))
                draft_scalars(policy["once"])
            for name in ("ladder", "protect", "flatten"):
                values = policy.get(name, [] if name != "ladder" else None)
                if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                    raise ValueError("Invalid scale list")
    if draft.recipe is not None:
        draft_keys(draft.recipe, "template_id version name body author archived created_at")
        if (not isinstance(draft.recipe.get("name"), str)
                or not isinstance(draft.recipe.get("template_id"), str)
                or type(draft.recipe.get("version")) is not int or draft.recipe["version"] < 1):
            raise ValueError("Invalid template identity")
        body = draft.recipe.get("body")
        draft_keys(body, "slots steps required management_end")
        if not isinstance(body.get("steps"), list) or not isinstance(body.get("slots"), list):
            raise ValueError("Invalid draft recipe")
        for step in body["steps"]:
            draft_keys(step, "id module intent condition requires_break_even priority portions defensive "
                       "trigger targets after dependency initial_stop_v1 capture_fixed")
            draft_keys(step.get("intent"), "action order_type original_fraction close_remaining small_share_policy "
                       "sl_policy sizing entry_policy position_step")
            draft_scalars(step["intent"])
            draft_keys(step.get("condition"), "kind source threshold scale exit_shape protection_shape entry_shape")
            guard = step["condition"].get("protection_shape")
            if guard is not None:
                draft_keys(guard, "timeframe protection boundary")
                draft_scalars(guard, ("protection", "boundary"))
                if "protection" in guard:
                    StopProtection.model_validate(guard["protection"])
                if "boundary" in guard:
                    draft_keys(guard["boundary"], "basis direction confirmation retest_bars stop target price")
                    draft_scalars(guard["boundary"])
            shape = step["condition"].get("entry_shape")
            if shape is not None:
                draft_keys(shape, "basis direction timeframe multiplier offset_atr_period max_chase_atr "
                           "window_minutes trigger protect_fill entry_offset_v1 trend_pending_v1")
                if "entry_offset_v1" in shape:
                    CaptureOffset.model_validate(shape["entry_offset_v1"])
                if "trend_pending_v1" in shape and shape["trend_pending_v1"] != {"missed": "wait"}:
                    raise ValueError("模板须重新确认追入与失效条件")
                draft_scalars({k:v for k,v in shape.items() if k not in {"entry_offset_v1", "trend_pending_v1"}})


class StopDraft(Input):
    # Permit partially typed values only on the non-executable editor path.
    kind: Literal["candle"]
    timeframe: Literal["M1","H1","H4","D1"]
    shift: int = Field(ge=0,le=3,strict=True)
    atr_period: int = Field(ge=0,le=999,strict=True)
    atr_multiple: str = Field(max_length=32,pattern=r"^\d*\.?\d*$")
    minimum_distance: str | None = Field(default=None,max_length=32,pattern=r"^\d*\.?\d*$",exclude_if=lambda v:v is None)


class EntryDraft(Input):
    trend_pending_v1: TrendPending | None = Field(default=None, exclude_if=lambda v: v is None)
    captureOffset: bool = True
    capturePeriod: str = Field(default="14", pattern=r"^[0-9]{0,3}$")
    captureMultiple: str = Field(default="0.3", max_length=29, pattern=r"^[0-9]*[.]?[0-9]*$")
    capture_fixed: bool | None = Field(default=None, exclude_if=lambda v:v is None)
    symbol: Identifier
    side: Literal["buy", "sell"]
    mode: Literal["pending", "capture", "trend"]
    timeframe: Literal["M1", "H1", "H4", "D1"]
    window_minutes: int = Field(default=5, ge=1, le=60)
    initial_stop_v1: StopDraft | None = Field(default=None, exclude_if=lambda v:v is None)
    pendingKind: Literal["auto", "stop", "limit"]
    compare: Literal["", "above", "below"]
    onClose: bool
    offset: bool
    protectFill: bool
    budget: bool
    showTp: bool
    target: Price | Literal[""]
    sl: Price | Literal[""]
    tp: Price | Literal[""]
    lots: Price | Literal[""]
    loss: Price | Literal[""]
    spread: Price | Literal[""]
    deviation: Price | Literal[""]
    chase: Price | Literal[""]
    multiplier: Price | Literal[""]
    atrPeriod: str = Field(pattern=r"^[0-9]{0,3}$")
    hours: str = Field(pattern=r"^(saved|[0-9]{1,3})$")
    days: str = Field(pattern=r"^(saved|until_flat|[0-9]{1,3})?$")
    entry: int | None = Field(None, gt=0)
    management: int | None = Field(None, gt=0)
    points: list[ExitLinePoint] = Field(max_length=2)
    source_revision: Identifier | None = None
    rules: list[dict] = Field(max_length=29)
    scale: dict | None = None
    recipe: dict | None = None

    @model_validator(mode="after")
    def bounded(self):
        if len(self.model_dump_json()) > 65536:
            raise ValueError("Draft is too large")
        if self.trend_pending_v1 and (self.mode != "trend" or self.onClose):
            raise ValueError("滚动挂单草稿与入场方式冲突")
        check_editor_shapes(self)
        return self


class OpeningChoice(Input):
    dispatch_until: int | None = Field(default=None, strict=True, gt=0, exclude_if=lambda v:v is None)
    clock: Literal["first_recovery_v1"] | None = Field(default=None, exclude_if=lambda v:v is None)
    strategy: Literal["original_only", "chase", "retest", "improve"]
    overflow: Literal["skip", "retest"] = "skip"
    unit: Literal["R", "pip", "ATR"] = "R"
    distance: Price | None = None
    maximum: Price | None = None
    timeframe: Literal["H1", "H4", "D1"] | None = None
    period: int | None = Field(None, ge=2, le=100)
    min_rr: Price | None = None

    @model_validator(mode="after")
    def compatible(self):
        if self.dispatch_until is not None and not self.clock:
            raise ValueError("An earlier dispatch cutoff requires first recovery")
        market = self.strategy in {"chase", "improve"}
        if self.overflow == "retest" and self.strategy != "chase":
            raise ValueError("Only Stop chase can convert to a retest")
        retest = self.strategy == "retest" or self.overflow == "retest"
        if market != (self.distance is not None) or retest != (self.maximum is not None):
            raise ValueError("Check authorized opening distances")
        if not (market or retest) and self.unit != "R":
            raise ValueError("No units for original orders")
        if (self.unit == "ATR") != (self.timeframe is not None) or (self.unit == "ATR") != (self.period is not None):
            raise ValueError("Provide timeframe and period only for ATR")
        if any(v is not None and Decimal(v) <= 0 for v in (self.distance, self.maximum, self.min_rr)):
            raise ValueError("Opening limits must be positive")
        return self


class TouchPolicy(Input):
    mode: Literal["touch_v1"]
    parts: int = Field(3, ge=1, le=10, strict=True)


class ManualPolicy(Input):
    mode: Literal["manual_v1"]
    parts: int = Field(1, ge=1, le=10, strict=True)


class PlanSpec(Input):
    entry_policy: TouchPolicy | None = Field(None, exclude_if=lambda v:v is None)

    @property
    def touch(self):
        return self.entry_policy is not None

    def entry_due(self, at):
        cutoff = self.entry_deadline or self.expires_at
        return cutoff is not None and at >= cutoff

    opening_policy_v3: dict | None = Field(default=None, exclude_if=lambda v:v is None)

    @property
    def opening_policy(self):
        return self.opening_policy_v3 or self.opening_policy_v2

    @model_validator(mode="after")
    def opening_version(self):
        if self.opening_policy_v3 is not None and (
            self.opening_policy_v2 is not None
            or self.opening_policy_v3.get("clock") != "first_recovery_v1"
        ):
            raise ValueError("Invalid opening authorization")
        return self

    opening_policy_v2: dict | None = Field(default=None, exclude_if=lambda v:v is None)

    entry_draft_v1: EntryDraft | None = Field(default=None, exclude_if=lambda v:v is None)
    pending_scale: Step | None = Field(default=None, exclude_if=lambda v:v is None)
    management_rules: ManagementRules | None = None
    split_entry: Literal["broker_tp_v1"] | None = None
    template_source: TemplateSource | None = None
    group_external: bool = Field(default=False, strict=True)
    external: dict[Identifier, ExternalBinding] = Field(default_factory=dict, max_length=30)
    takeover: dict[Identifier, Takeover] = Field(default_factory=dict, max_length=30)
    schema_version: Literal[1, 2] = 1
    idea: str = Field(default="", max_length=2000)
    positions: dict[Identifier, Identifier] = Field(default_factory=dict, max_length=30)
    group_budget_usd: Price | None = None
    add_deadline: int | None = Field(default=None, gt=0)
    max_adds: int = Field(default=0, ge=0, le=29)
    attached: PositionBinding | None = None
    title: str = Field(min_length=1, max_length=120)
    expires_at: int | None = Field(gt=0)
    management_end: Literal["fixed","until_flat"] = "fixed"

    def management_due(self, at):
        return self.expires_at is not None and at >= self.expires_at

    def bounded(self, cutoff):
        if cutoff is None:
            raise ValueError("Each operation requires a finite cutoff")
        return cutoff if self.expires_at is None else min(cutoff,self.expires_at)
    entry_deadline: int | None = Field(default=None, gt=0)
    max_account_risk_usd: Price
    notify_ntfy: bool = False
    steps: list[Step] = Field(max_length=30)

    @model_validator(mode="after")
    def ordered_steps(self):
        for step in self.steps:
            if step.cancel_entry_remainder and not (
                self.touch and step.module == "exit" and step.intent.action == "close"
                and step.intent.close_remaining and not step.after and not step.portions
                and step.trigger == self.steps[0].id and step.targets == [step.trigger]
                and step.exit_scope == "selected_positions" and step.intent.position_step == step.trigger
            ):
                raise ValueError("联动撤销首仓余单只适用于明确绑定触价首仓的整组全平规则")
        for rule in self.entry_draft_v1.rules if self.entry_draft_v1 else ():
            if "cancel_entry_remainder" in rule and not (
                rule["cancel_entry_remainder"] is True and self.touch and rule.get("action") == "all"
            ):
                raise ValueError("只有触价首仓全平规则可选择撤销余单")
        if self.touch:
            if (self.schema_version != 2 or self.management_end != "until_flat" or self.expires_at
                    or self.entry_deadline or self.opening_policy or self.split_entry):
                raise ValueError("新版首仓只支持长期有效的触价挂单")
            if self.entry_draft_v1:
                draft = self.entry_draft_v1
                if draft.onClose or (draft.trend_pending_v1 and draft.trend_pending_v1.missed == "chase"):
                    raise ValueError("触价草稿不支持收盘确认或追入")
            elif not self.steps or self.steps[0].module != "entry" or self.steps[0].intent.action != "open":
                raise ValueError("触价入场必须有首仓")
            for step in self.steps:
                signal = step.condition.signal
                if step.module == "entry" and (
                    step is not self.steps[0] or step.intent.order_type in {"buy","sell"}
                    or step.condition.kind not in {"immediate","price_signal","candle_capture"}
                    or (step.condition.capture and step.condition.capture.trigger != "intrabar")
                    or (signal and signal.trend_pending_v1 and signal.trend_pending_v1.missed != "wait")
                ):
                    raise ValueError("仅支持盘中触价挂单，关闭收盘确认、错过结束和追入")
                if step.condition.scale:
                    step.condition.scale.require_pending()
                if step.module == "add" and not step.condition.scale:
                    raise ValueError("请改用触价加仓")
        if self.entry_draft_v1:
            if self.schema_version != 2 or self.steps or self.expires_at is not None or (
                self.model_fields_set - {"entry_draft_v1","title","idea","max_account_risk_usd",
                                         "notify_ntfy","schema_version","steps","expires_at","entry_policy","management_end"}
            ):
                raise ValueError("Unresolved draft cannot carry execution instructions")
            return self
        if self.management_end=="until_flat":
            if (self.schema_version!=2 or self.expires_at is not None or self.split_entry or
                not (self.touch or self.management_rules or any(s.module in {"protection","exit"} for s in self.steps))):
                raise ValueError("持续管理须有明确的持仓管理规则")
            if any(s.module=="entry" for s in self.steps) and (not self.touch and not self.entry_deadline):
                raise ValueError("入场截止不能为空")
            if any(s.module=="add" for s in self.steps) and not self.add_deadline:
                raise ValueError("加仓截止不能为空")
        elif not self.expires_at:
            raise ValueError("固定期限须指定管理截止")
        for step in self.steps:
            if (step.initial_stop_v1 or step.capture_fixed_sl) and (
                self.schema_version != 2 or step is not self.steps[0] or self.split_entry or (not self.touch and not self.entry_deadline)
                or self.positions or self.attached or self.external or step.module != "entry"
                or step.after or step.trigger or step.targets or step.condition.kind not in {"immediate","price_signal","candle_capture"}
                or (step.condition.kind=="immediate" and step.intent.order_type in {"buy","sell"})
                or (step.condition.signal and step.condition.signal.basis=="sma20_v1")
            ):
                raise ValueError("K 线初始止损需要单票入场条件和期限")
            signal = step.condition.signal
            if signal and (self.schema_version != 2 or self.steps[0] is not step or self.split_entry
                    or self.positions or self.external or self.attached or (not self.touch and not self.entry_deadline)
                    or step.module != "entry" or step.after or step.intent.action != "open"):
                raise ValueError("Invalid supervised price entry")
            if not signal:
                continue
            kind = step.intent.order_type
            rolling = signal.trend_pending_v1
            if rolling:
                if (self.opening_policy or step.targets or step.trigger or step.intent.pending_until
                        or kind not in {"buy_stop", "sell_stop", "buy_limit", "sell_limit"}
                        or (signal.direction == "above") != (kind in {"buy_stop", "sell_limit"})
                        or (rolling.missed == "chase" and kind.endswith("_limit"))
                        or sum(s.module == "entry" for s in self.steps) != 1):
                    raise ValueError("趋势线挂单类型、方向或执行策略不匹配")
            elif kind not in {"buy", "sell"} and (
                kind not in {"buy_stop", "sell_stop"} or signal.basis != "price" or not signal.multiplier
                or (signal.direction == "above") != (kind == "buy_stop")
            ):
                raise ValueError("Invalid supervised price entry")
        if self.split_entry:
            opening = [step for step in self.steps if step.module == "entry"]
            if (self.schema_version != 2 or self.attached or self.external or self.positions or self.management_rules
                    or len(opening) != 2 or opening != self.steps[:2] or (not self.touch and not self.entry_deadline)
                    or any(step.id in {"entry-cancel", "entry-cancel-remainder"} for step in self.steps)):
                raise ValueError("Split entry requires two initial entries and a shared entry deadline")
            first, remainder = (step.intent for step in opening)
            if (any(step.after or step.trigger or step.targets or step.condition.kind != "immediate"
                    or step.intent.action != "open" or step.intent.sizing != "fixed_lots_v1" for step in opening)
                    or first.symbol != remainder.symbol or first.rule_version != remainder.rule_version
                    or first.order_type != remainder.order_type or Decimal(first.price) != Decimal(remainder.price)
                    or first.tp is None or Decimal(first.tp) <= 0
                    or (remainder.tp is not None and Decimal(remainder.tp) == Decimal(first.tp))):
                raise ValueError("Split entries require the same contract, side and entry price, with a distinct first-ticket TP")
        scales = [step for step in self.steps if step.condition.scale]
        if self.pending_scale:
            if (self.steps or self.pending_scale.trigger or not self.pending_scale.condition.scale
                    or self.positions or self.external or self.attached or self.schema_version != 2):
                raise ValueError("未绑定加仓只能保存为待加入持仓的草稿")
        if scales or self.pending_scale:
            if (self.schema_version != 2 or self.split_entry or self.attached or not self.max_adds
                    or not self.add_deadline or not self.group_budget_usd
                    or any(s.module=="add" and not s.condition.scale for s in self.steps)):
                raise ValueError("请指定加仓期限、次数和组预算，不能与旧单次加仓混用")
            by_id = {s.id:s for s in self.steps}
            references = set()
            if len(self.positions)+len(self.external)+len([s for s in self.steps if s.module=="entry"])+len(scales)*self.max_adds > 30:
                raise ValueError("预期持仓超过 30 笔")
            for step in scales:
                policy = step.condition.scale
                ref = by_id.get(step.trigger)
                if not step.trigger or step.trigger in references or (
                        step.trigger not in self.positions and step.trigger not in self.external
                        and (not ref or ref.module!="entry" or ref.intent.action!="open"
                             or ref.intent.order_type.split("_")[0]!=step.intent.order_type
                             or ref.intent.symbol != step.intent.symbol
                             or ref.intent.rule_version != step.intent.rule_version)):
                    raise ValueError("请选择唯一的同向参考仓")
                references.add(step.trigger)
                for name in policy.flatten:
                    rule = by_id.get(name)
                    if not rule or not rule.exit_window_seconds or not rule.intent.close_remaining or (
                            step.trigger not in (rule.targets or [rule.intent.position_step])):
                        raise ValueError("只可预授权覆盖原仓的 OMS 全平规则")
                for name in policy.protect:
                    rule = by_id.get(name)
                    if (not rule or rule.module != "protection" or rule.intent.position_step != step.trigger
                            or rule.intent.tp is not None or rule.after):
                        raise ValueError("请选择参考仓的独立保护规则")
                if any(step.id in [*other.targets,other.trigger,other.intent.position_step,other.after] for other in self.steps):
                    raise ValueError("请通过加仓授权绑定未来持仓")
        groups = {}
        if self.management_rules:
            groups = {rule.group_key: rule for rule in self.management_rules.rules if rule.group}
            for step in self.steps:
                if step.id in groups and not step.exit_scope:
                    raise ValueError("A unified rule must keep its explicit position scope")
            if (self.schema_version != 2 or self.attached or self.entry_deadline
                    or any((step.module not in {"protection", "exit"} or
                           ((step.targets or step.trigger) and not step.exit_scope)) for step in self.steps if not step.condition.scale)
                    or (bool(self.steps) != bool(self.positions or self.external))
                    or any(step.intent.symbol != self.management_rules.symbol for step in self.steps)):
                raise ValueError("Management rules require an unbound draft or a matching management-only plan")
        elif not self.steps and not self.pending_scale:
            raise ValueError("A plan needs executable steps or unbound management rules")
        if self.entry_deadline and self.expires_at and self.entry_deadline > self.expires_at:
            raise ValueError("Entry deadline must not exceed management expiry")
        if self.schema_version == 1:
            if self.model_fields_set & {"idea", "group_external", "external", "takeover", "positions", "group_budget_usd", "add_deadline", "max_adds"} or any(
                st.model_fields_set & {"requires_break_even", "module", "rule_id", "trigger", "targets", "target_lots", "retain_broker_tp",
                                       "exit_scope", "priority", "occurrences"}
                or st.condition.managed_exit for st in self.steps
            ):
                raise ValueError("Module fields require schema_version=2")
        else:
            if self.group_external and len(self.external) < 2:
                raise ValueError("Grouping requires at least two newly adopted positions")
            if any(len(k) > 40 for k in self.positions.keys() | self.external.keys()):
                raise ValueError("Position aliases must fit a step ID")
            if (self.external.keys() & self.positions.keys() or not self.takeover.keys() <= self.positions.keys()
                    or len(set(self.positions.values())) != len(self.positions)
                    or len({v.ticket for v in self.external.values()}) != len(self.external)
                    or len(self.external) + len(self.positions) > 30):
                raise ValueError("Distinct positions and matching transfer references required")
            actions = {"entry": {"open", "cancel"}, "protection": {"modify"}, "add": {"open"}, "exit": {"close"}}
            if self.add_deadline and self.expires_at and self.add_deadline > self.expires_at:
                raise ValueError("Invalid add deadline")
            if self.group_budget_usd is not None and Decimal(self.group_budget_usd) <= 0:
                raise ValueError("Invalid budget")
            for step in self.steps:
                if step.intent.action not in actions.get(step.module, set()) or step.id in self.positions or step.id in self.external:
                    raise ValueError("Rule module must match its action and have a distinct ID")
                if step.requires_break_even and step.module != "add":
                    raise ValueError("A protection prerequisite only applies to scale-ins")
                if step.module == "add" and step.intent.order_type not in {"buy", "sell"}:
                    raise ValueError("Adds require a protected market order")
                if step.exit_scope and (step.module != "exit" or len(set(step.targets)) < (
                        1 if step.exit_window_seconds or step.portions or step.cancel_entry_remainder or step.id in groups or step.condition.kind == "net_profit" else 2)):
                    raise ValueError("Selected-position exits need at least two distinct targets")
                if step.target_lots and (not step.exit_scope or
                        set(step.target_lots) != set(step.targets) or
                        any(Decimal(value) <= 0 for value in step.target_lots.values())):
                    raise ValueError("Per-position exit quantities must cover the approved exit targets")
        seen = set()
        entries = {"holding": self.attached.symbol} if self.attached else {}
        entries.update({k: v.symbol for k, v in self.external.items()})
        fractions = {}
        capture_steps = []
        broker_tp_targets = set()
        for step in self.steps:
            if step.id in seen or (step.after is not None and step.after not in seen):
                raise ValueError("Unique ordered step IDs and earlier dependencies required")
            if self.attached and (step.id == "holding" or step.intent.position_step != "holding"
                                  or (step.condition.kind not in {"at_or_above", "at_or_below", "immediate"})
                                  or (step.condition.kind == "immediate" and
                                      not (step.module == "protection" and step.intent.action == "modify" and step.intent.tp is not None))):
                raise ValueError("An attached plan may only manage its confirmed holding")
            fixed_stop = step.module == "protection" and step.intent.sl is not None and Decimal(step.intent.sl) > 0
            if step.module != "add" and step.condition.kind in {"at_or_above", "at_or_below"} and (
                    not step.intent.position_step or (step.intent.action != "close" and
                    step.intent.sl_policy != "entry_break_even_v1" and not fixed_stop) or step.intent.tp is not None
                    or step.intent.price is not None):
                raise ValueError("Level actions require managed exit or break-even")
            seen.add(step.id)
            if self.schema_version == 2 and step.intent.action == "modify" and step.intent.tp is not None:
                if (step.condition.kind != "immediate" or not step.intent.position_step or step.intent.sl is not None
                        or step.intent.price is not None or step.intent.sl_policy != "fixed_v1"
                        or Decimal(step.intent.tp) < 0 or step.intent.position_step in broker_tp_targets):
                    raise ValueError("Broker TP requires one immediate TP-only action per approved position")
                broker_tp_targets.add(step.intent.position_step)
            boundary = step.condition.managed_exit.boundary if step.condition.managed_exit else None
            trail = step.condition.kind in {"trail_after_r", "protection_v1"} or bool(boundary and boundary.stop)
            if boundary and (step.intent.action=="modify") != bool(boundary.stop):
                raise ValueError("Boundary must identify its authorized action")
            if boundary and boundary.stop and step.intent.sl is not None:
                raise ValueError("Stop comes from the approved boundary")
            if step.condition.kind == "protection_v1" and (self.schema_version != 2 or step.intent.sl is not None
                    or step.intent.action != "modify" or step.targets):
                raise ValueError("Protection computes the stop for one managed position")
            if trail != (step.intent.sl_policy == "confirmed_trail_v1"):
                raise ValueError("Trailing protection requires a versioned rule and confirmation source")
            if trail and (step.module != "protection" or step.intent.tp is not None or step.intent.price is not None):
                raise ValueError("Trailing protection only tightens a managed stop")
            if step.module=="add" and boundary:
                if (boundary.basis!="trend" or boundary.confirmation!="close" or not step.trigger
                        or step.after or step.targets or step.intent.position_step or not step.requires_break_even):
                    raise ValueError("Scale-in requires confirmed trend crossing and protected original position")
            elif step.condition.managed_exit and (step.module != ("protection" if trail else "exit") or not step.intent.position_step
                    or (step.condition.kind == "net_profit" and not step.exit_scope)
                    or (step.condition.kind == "after_bars" and step.targets and not step.exit_scope)):
                raise ValueError("Managed exit requires an approved compatible position scope")
            if (step.condition.managed_exit and step.condition.managed_exit.execute_at is not None
                    and self.management_due(step.condition.managed_exit.execute_at)):
                raise ValueError("Scheduled exit must start before management expires")
            if step.module != "add" and step.condition.source == "mt4_r_v1" and not step.intent.position_step:
                raise ValueError("R conditions require a managed original-position reference")
            if step.condition.drawing and (step.intent.action != "close" or not step.intent.position_step):
                raise ValueError("Drawing alerts may only trigger exits of an approved position")
            if step.condition.dynamic:
                if (Decimal(step.condition.dynamic.stop_buffer) < 0 or
                    (Decimal(step.condition.dynamic.stop_buffer) and step.condition.dynamic.root_policy == "fixed_sl_v1")):
                    raise ValueError("A nonnegative buffer requires an observed H4 root")
                binding = step.condition.dynamic
                expected = "cross_above" if binding.direction == "above" else "cross_below"
                if step.condition.kind != expected:
                    raise ValueError("ATR threshold direction must match the crossing")
                if binding.root_policy != "fixed_sl_v1" and (step.intent.action != "open" or step.intent.order_type not in {"buy", "sell"}):
                    raise ValueError("Observed root demo policy only supports protected market entry")
            if step.intent.gtc or step.intent.pending_until is not None:
                raise ValueError("Native deadlines are derived from the approved plan")
            if step.condition.capture:
                capture_steps.append(step)
                if step.intent.entry_policy == "candle_capture_v2":
                    if (self.schema_version != 2 or self.steps[0] is not step or step.module != "entry"
                            or (not self.touch and not self.entry_deadline) or self.external or self.positions or self.attached
                            or step.after or step.trigger or step.targets or step.intent.action != "open"
                            or step.intent.tp is not None or step.intent.position_step):
                        raise ValueError("Expected an independent capture entry")
                elif (step.condition.capture.entry_offset_v1 or step.condition.capture.trigger != "intrabar" or step.condition.capture.protect_fill
                        or step.after or step.intent.tp is not None or step.intent.action != "open" or step.intent.entry_policy != "candle_capture_v1" or
                        step.intent.order_type != "sell_stop" or step.intent.position_step):
                    raise ValueError("Candle capture requires one standalone dynamic short entry")
            elif step.intent.entry_policy in {"candle_capture_v1", "candle_capture_v2"}:
                raise ValueError("Candle capture entry policy requires a versioned candle capture condition")
            if step.condition.kind == "expiry" and step.intent.action != "cancel":
                raise ValueError("Expiry steps may only cancel an unfilled pending order")
            if step.intent.action == "open" and not step.condition.scale:
                entries[step.id] = step.intent.symbol
            if step.intent.position_step:
                ref = step.intent.position_step
                if ref in self.positions:
                    entries.setdefault(ref, step.intent.symbol)
                if ref not in entries or ref == step.id:
                    raise ValueError("Position reference must name an earlier approved opening step")
                if entries[ref] != step.intent.symbol:
                    raise ValueError("Exit symbol must match its opening step")
            if step.exit_offset:
                if (not step.exit_window_seconds or step.condition.kind not in {
                        "at_or_above","at_or_below","close_above","close_below"}
                        or step.condition.source == "mt4_r_v1"):
                    raise ValueError("ATR offsets require a price-based exit")
            if step.condition.kind == "drawdown_r" and not step.exit_window_seconds:
                raise ValueError("Drawdown exits require an approved execution window")
            if step.exit_window_seconds is not None:
                if (self.schema_version != 2 or step.module != "exit" or step.intent.action != "close"
                        or not (step.condition.kind in {"at_or_above", "at_or_below"} or step.condition.managed_exit)):
                    raise ValueError("Only managed exits accept a sample-based execution window")
                if step.condition.managed_exit and step.condition.managed_exit.window_minutes != 30:
                    raise ValueError("Specify the exit window in one unit")
            if step.defensive and (self.schema_version!=2 or step.module != "exit" or step.intent.action != "close"):
                raise ValueError("Defensive exits must use an authorized close")
            if step.intent.action == "close" and not (step.portions or
                    (step.intent.lots is not None and Decimal(step.intent.lots) > 0) or
                    step.intent.original_fraction or step.intent.close_remaining or step.target_lots):
                raise ValueError("Closing needs an approved quantity")
            if step.targets:
                if (step.module != "exit" or step.trigger != step.intent.position_step
                        or step.intent.position_step not in step.targets or len(set(step.targets)) != len(step.targets)):
                    raise ValueError("A group exit must name its trigger position and approved targets")
                for ref in step.targets:
                    symbol = entries.get(ref) or (
                        step.intent.symbol if ref in self.positions or any(
                            s.id == ref and s.module == "add" and s.intent.symbol == step.intent.symbol
                            for s in self.steps) else None)
                    if symbol != step.intent.symbol:
                        raise ValueError("Group exit targets must match its contract")
                if step.intent.lots is not None:
                    raise ValueError("Group fixed quantities must be specified for each target")
                if step.target_lots and (step.intent.original_fraction or step.intent.close_remaining):
                    raise ValueError("Choose per-target fixed quantities or a shared fraction/remainder")
            if step.intent.original_fraction is not None:
                for target in step.targets or [step.intent.position_step]:
                    fractions[target] = fractions.get(target, Fraction(0)) + Fraction(step.intent.original_fraction)
                    if fractions[target] > 1:
                        raise ValueError("Original-position exit responsibilities cannot exceed one")
            if step.intent.lots is not None and step.intent.original_fraction is not None:
                raise ValueError("Choose an explicit quantity or original fraction")
            if step.retain_broker_tp and step.module != "exit":
                raise ValueError("Only an exit can explicitly keep existing broker TP")
        from .portions import validate
        validate(self)
        broker_levels = {step.intent.position_step: Decimal(step.intent.tp) for step in self.steps
                         if step.intent.position_step in broker_tp_targets and step.intent.tp is not None}
        entry_levels = {step.id: Decimal(step.intent.tp) for step in self.steps
                        if step.intent.action == "open" and step.intent.tp is not None}
        for step in self.steps:
            if step.module != "exit" or step.condition.source != "mt4_exit_v1":
                continue
            if any(Decimal(step.condition.threshold) in (broker_levels.get(ref), entry_levels.get(ref))
                   for ref in step.targets or [step.intent.position_step]):
                raise ValueError("The same target cannot use both broker TP and OMS price exit")
        if capture_steps and (len(capture_steps) != 1 or len(entries) != 1):
            raise ValueError("A candle capture plan contains exactly one entry opportunity")
        if Decimal(self.max_account_risk_usd) <= 0:
            raise ValueError("Positive cumulative account risk limit required")
        return self


class AccountQuery(Input):
    account_id: Identifier


class PreviewExit(Input):
    portions: int | None = Field(default=None, ge=2, le=10, strict=True)
    lots: Price | None = None
    original_fraction: Price | Literal["1/3", "2/3"] | None = None

    @model_validator(mode="after")
    def valid_size(self):
        if sum(v is not None for v in (self.portions, self.lots, self.original_fraction)) != 1:
            raise ValueError("选择一种分批数量")
        if self.lots is not None and Decimal(self.lots) <= 0:
            raise ValueError("平仓手数须为正")
        if self.original_fraction is not None and not 0 < Fraction(self.original_fraction) <= 1:
            raise ValueError("平仓比例无效")
        return self


class StopSizing(Input):
    parts: int | None = Field(None, ge=1, le=10, strict=True)
    legacy_capture_sample: bool = False
    exits: list[PreviewExit] = Field(default_factory=list, max_length=100)
    price: Price
    lots: Price
    max_loss_usd: Price
    max_account_risk_usd: Price
    max_deviation: Price
    group_budget_usd: Price | None = None
    tp: Price | None = None
    market: bool
    dynamic: bool
    rule_version: Identifier


class StopPreview(AccountQuery):
    sizing: StopSizing | None = None
    symbol: Identifier
    revision_id: Identifier
    side: Literal["buy","sell"]
    initial_stop_v1: CandleInitialStopV1 | None = None
    fixed_sl: Price | None = None
    rolling: PriceSignal | None = None

    @model_validator(mode="after")
    def check_preview(self):
        if bool(self.initial_stop_v1) == bool(self.fixed_sl):
            raise ValueError("请选择一种初始止损")
        if self.fixed_sl and (not self.rolling or Decimal(self.fixed_sl) <= 0):
            raise ValueError("固定止损试算需要滚动规则和正止损价")
        if self.rolling and (not self.rolling.trend_pending_v1 or not self.sizing or self.sizing.market
                             or self.sizing.legacy_capture_sample):
            raise ValueError("滚动试算需要挂单参数")
        return self


class TrendPreview(AccountQuery):
    symbol: Identifier
    module: Literal["entry", "protection", "add", "exit"]
    composite_id: Identifier
    revision_id: Identifier
    calendar: Literal["utc0", "ny17"]
    timeframe: Literal["M1", "H1", "H4", "D1"]
    tick: Price
    points: list[ExitLinePoint] = Field(min_length=2, max_length=2)
    ohlc: list[tuple[Price, Price, Price, Price]] = Field(min_length=2, max_length=2)
    latest: int = Field(ge=0, strict=True)
    count: int = Field(ge=2, strict=True)


class OffsetPreview(AccountQuery):
    symbol: Identifier
    revision_id: Identifier
    timeframe: Literal["H1", "H4", "D1"]
    period: int = Field(ge=2, le=200, strict=True)


class EquityHistoryQuery(AccountQuery):
    period: Literal["7", "30", "3m", "6m", "year"] = "30"
    year: int | None = Field(default=None, ge=2000, le=2100)
    granularity: Literal["hour", "day"] = "hour"


class EquityReference(AccountQuery):
    year: int | None = Field(ge=2000, le=2100)
    expected_year: int | None = Field(ge=2000, le=2100)
    idempotency_key: Identifier


class ResumeEquity(AccountQuery):
    paused_at: int = Field(gt=0)
    idempotency_key: Identifier


class ExecutionSwitch(AccountQuery):
    environment: Literal["demo", "live"]
    enabled: bool
    idempotency_key: Identifier


class WorkflowQuery(AccountQuery):
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=90)
    group: Literal["processing","watching","ended"] | None = None


class StateQuery(AccountQuery):
    order_offset: int = Field(default=0, ge=0)
    history_offset: int = Field(default=0, ge=0)
    plan_offset: int = Field(default=0, ge=0)


class TemplateQuery(AccountQuery):
    template_id: Identifier | None = None
    version: int | None = Field(default=None, gt=0)
    cursor: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=200)


class SaveTemplate(AccountQuery):
    template_id: Identifier | None = None
    expected_version: int = Field(ge=0)
    idempotency_key: Identifier
    name: str | None = Field(default=None, min_length=1, max_length=100)
    source_plan_id: Identifier | None = None
    source_version: int | None = Field(default=None, gt=0)
    modules: list[Literal["entry","protection","add","exit"]] = Field(default_factory=list,max_length=4)
    archive: bool = False

    @model_validator(mode="after")
    def valid_source(self):
        if bool(self.template_id) != bool(self.expected_version):
            raise ValueError("Template revision requires current version")
        if self.archive:
            if not self.template_id or self.source_plan_id or self.source_version or self.name or self.modules:
                raise ValueError("Archive only an existing template")
        elif not (self.name and self.name.strip() and self.source_plan_id and self.source_version):
            raise ValueError("Template name and source revision required")
        return self


class PlanQuery(AccountQuery):
    plan_id: Identifier


class EntryTerms(Input):
    hours: Literal[1, 4, 12, 24, 48, 72, 168, 336, 720] | None = None
    days: Literal[1, 3, 7, 14, 30, 60, 90, 180, 365] | None = None


class OpeningContext(AccountQuery):
    symbol: Identifier


class SavePlan(AccountQuery):
    opening_choice: OpeningChoice | None = Field(default=None, exclude_if=lambda v:v is None)

    entry_terms: EntryTerms | None = Field(default=None, exclude_if=lambda v:v is None)
    idempotency_key: Identifier
    plan_id: Identifier | None = None
    expected_version: int = Field(ge=0)
    spec: PlanSpec


class DirectOpenReview(Input):
    price: Price
    observed_at: int = Field(gt=0)
    rule_version: Identifier
    lots: Price

    @model_validator(mode="after")
    def positive(self):
        if Decimal(self.price) <= 0 or Decimal(self.lots) <= 0:
            raise ValueError("Quote price and estimated lots must be positive")
        return self


class DirectOpen(AccountQuery):
    entry_policy: ManualPolicy | None = Field(None, exclude_if=lambda v:v is None)
    idempotency_key: Identifier
    symbol: Literal["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"]
    order_type: Literal["buy", "sell"]
    risk_usd: Price | None = None
    review: DirectOpenReview | None = None
    sl: Price
    tp: Price | None = None

    @model_validator(mode="after")
    def positive_prices_and_risk(self):
        if any(value is not None and Decimal(value) <= 0 for value in (self.sl, self.tp, self.risk_usd)):
            raise ValueError("Protection prices and allowed loss must be positive")
        return self


class RefreshEntry(PlanQuery):
    version: int = Field(gt=0)
    idempotency_key: Identifier


class ApprovePlan(PlanQuery):
    review_expires: int | None = Field(default=None, gt=0, exclude_if=lambda v: v is None)
    review_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$", exclude_if=lambda v: v is None)
    control_seq: int | None = Field(default=None,ge=0)
    impact_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    version: int = Field(gt=0)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: Identifier


class RetryReview(PlanQuery):
    version: int = Field(gt=0)
    step_id: Identifier
    command_id: Identifier


class RetryApproval(RetryReview):
    deadline: int
    price: Price
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: Identifier


class ReleasePlan(ApprovePlan):
    review_digest: str = Field(pattern=r"^[a-f0-9]{64}$")


class ApplyPlan(ReleasePlan):
    confirm_entry: bool = Field(default=False, strict=True)
    approved_version: int = Field(ge=0)


class SubmitCommand(PlanQuery):
    version: int = Field(gt=0)
    step_id: str = Field(min_length=1, max_length=40)
    idempotency_key: Identifier


class CommandQuery(AccountQuery):
    command_id: Identifier


class ControlPlan(PlanQuery):
    control_seq: int | None = Field(default=None,ge=0)
    version: int = Field(gt=0)
    control: Literal["activate", "pause_entries", "stop_management", "archive"]
    archive_reason: Literal["reviewed", "voided"] = "reviewed"
    idempotency_key: Identifier


class EventQuery(AccountQuery):
    plan_id: Identifier | None = None
    command_id: Identifier | None = None
    before: Identifier | None = None
    limit: int = Field(default=50, ge=1, le=200)


class Receipt(Input):
    command_id: Identifier
    state: Literal["executing", "succeeded", "rejected", "unknown"]
    evidence: dict
    occurred_at: int | None = None


class ArchiveQuery(Input):
    account_id: Identifier
    group: Literal["closed", "pending_history", "cash", "held"] = "closed"
    symbol: str | None = Field(default=None, max_length=80)
    start: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    cursor: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=50, ge=1, le=200)


class ArchiveDetail(Input):
    replay_source: str | None = Field(default=None, min_length=1, max_length=64)
    replay_zone: str | None = Field(default=None, min_length=1, max_length=80)
    account_id: Identifier
    id: str = Field(min_length=64, max_length=64)


class PlanHistoryQuery(Input):
    outcome: Literal["closed","unfilled","cancelled","rejected","transferred","released","voided"] | None = None
    include_voided: bool = False
    account_id: Identifier
    symbol: str | None = Field(default=None, max_length=80)
    start: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    cursor: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


class MonthlyQuery(AccountQuery):
    year: int | None = Field(default=None, ge=1900, le=9998)


class MonthlyOrdersQuery(AccountQuery):
    year: int = Field(ge=1900, le=9998)
    month: int = Field(ge=1, le=12)
    mode: Literal["equity", "realized"] = "equity"
    cursor: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=200)


class PositionQuery(AccountQuery):
    plan_id: Identifier | None = None
    symbol: Identifier | None = None
    direction: Literal["buy", "sell"] | None = None
    available: bool | None = None
    cursor: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=200)


class GroupQuery(AccountQuery):
    group_id: Identifier


class ScaleEstimate(AccountQuery):
    add_deadline: int | None = Field(default=None, strict=True, gt=0)
    replay_days: int = Field(default=0,ge=0,le=20,strict=True)
    step: Step
    ticket: Identifier | None = None
    entry: Price | None = None
    lots: Price | None = None
    sl: Price | None = None
    max_adds: int = Field(ge=1, le=29)
    max_account_risk_usd: Price
    group_budget_usd: Price
    distance: Price
    stop_distance: Price | None = None
    atr_multiple: Literal["0.5", "1"] | None = None
    mode: Literal["once","daily","repeat"] | None = None

    @model_validator(mode="after")
    def reference(self):
        if not self.step.condition.scale or (not self.ticket and not (self.entry and self.lots and self.sl)):
            raise ValueError("请选择参考仓或提供完整入场估算")
        if any(Decimal(x)<=0 for x in [self.max_account_risk_usd,self.group_budget_usd,self.distance,
                                        self.entry,self.sl,self.lots,self.stop_distance] if x is not None):
            raise ValueError("试算参数应为正数")
        return self


class ApproveAndStart(ApprovePlan):
    expires: int = Field(gt=0)
    token: str = Field(pattern=r"^[a-f0-9]{64}$")


class WorkflowControl(PlanQuery):
    gap_id: Identifier | None = None
    rule_id: Identifier | None = None
    version: int = Field(gt=0)
    approved_version: int = Field(gt=0)
    control_seq: int = Field(ge=0)
    control: Literal["review_gap", "withdraw", "cancel_entry", "pause_risk", "pause_add", "resume_add", "stop_add"]
    idempotency_key: Identifier
