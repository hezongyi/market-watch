"""Version-one contracts. Prices and quantities must be finite decimal strings."""

import re
from decimal import Decimal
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
    comment: str | None = None
    open_time: str | None = None
    close_time: str | None = None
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


class CashOperation(Input):
    ticket: Identifier
    broker_time: int = Field(ge=0)
    amount: Price


class Snapshot(Input):
    mt4_minutes: dict[Literal["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"],
                      Annotated[list[tuple[int, Price, Price, Price, Price]], Field(max_length=2880)]] = Field(default_factory=dict)
    btc_minutes: list[tuple[int, Price, Price, Price, Price]] = Field(default_factory=list, max_length=2880)
    broker_credit: Price | None = None
    closed_net: Price | None = None
    ticket_identity_v1: bool = False
    file_ticket_identity_v1: bool = False
    pending_fill_identity_v1: bool = False
    pending_expiry_v1: bool = False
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
    action: Literal["open", "modify", "cancel", "close"]
    symbol: Literal["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"]
    rule_version: Identifier
    order_type: OrderType | None = None
    ticket: Identifier | None = None
    expected_identity: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    expected_order_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    position_step: str | None = Field(default=None, max_length=40)
    original_fraction: Price | None = None
    close_remaining: bool = False
    small_share_policy: Literal["skip_entry", "close_remaining"] = "skip_entry"
    lots: Price | None = None
    price: Price | None = None
    sl: Price | None = None
    tp: Price | None = None
    sizing: Literal["fixed_lots_v1", "risk_budget_usd_v1"] = "fixed_lots_v1"
    pending_until: int | None = Field(default=None, gt=0)
    entry_policy: Literal["fixed_v1", "candle_capture_v1"] = "fixed_v1"
    protection_policy: Literal["bounded_risk_v1", "explicit_clear_sl_demo_v1"] = "bounded_risk_v1"
    sl_policy: Literal["fixed_v1", "entry_break_even_v1"] = "fixed_v1"
    max_spread: Price
    max_deviation: Price
    max_loss_usd: Price

    @model_validator(mode="after")
    def shape(self):
        if any(Decimal(getattr(self, f)) <= 0 for f in ("max_spread", "max_deviation", "max_loss_usd")):
            raise ValueError("Explicit positive spread, deviation and risk limits required")
        if self.pending_until is not None and (self.action != "open" or self.order_type != "sell_stop"):
            raise ValueError("Native deadline requires a pending short entry")
        if self.action == "open":
            if not self.order_type or self.ticket or self.lots is None:
                raise ValueError("Opening needs an order type and quantity limit")
            if self.entry_policy == "candle_capture_v1":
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
                                                   not 0 < Decimal(self.original_fraction) <= 1):
            raise ValueError("Original fraction is only valid for a managed close, in (0,1]")
        if self.small_share_policy != "skip_entry" and self.original_fraction is None:
            raise ValueError("A fallback applies only to a fractional exit")
        if self.close_remaining and (self.action != "close" or not self.position_step or
                                     self.original_fraction is not None or self.lots is not None):
            raise ValueError("A remainder exit must refer only to the verified position")
        if self.action == "close" and self.lots is None and self.original_fraction is None and not self.close_remaining:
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


class CandleCapture(Input):
    composite_id: Identifier
    revision_id: Identifier
    history_version_id: Identifier | None = None
    mapping_id: Identifier | None = None
    calendar: Literal["utc", "ny17"]
    timeframe: Literal["M1", "H4", "D1"]
    period: Literal[14] = 14
    multiplier: Literal["0.3"] = "0.3"
    max_chase_atr: Price

    @model_validator(mode="after")
    def bounded_chase(self):
        if Decimal(self.max_chase_atr) <= 0:
            raise ValueError("A positive maximum chase distance in ATR units is required")
        return self


class DrawingExit(Input):
    alert_id: Identifier
    version: int = Field(gt=0)
    mode: Literal["close", "intrabar"]


class Condition(Input):
    kind: Literal["at_or_above", "at_or_below", "immediate", "cross_above", "cross_below", "expiry", "drawing_cross", "candle_capture"] = "immediate"
    # Execution quotes are a distinct, explicitly approved rule version.
    source: Literal["mt4_exit_v1", "mt4_bid_v1", "mt4_r_v1", "composite_atr03_h4_v1", "chart_alert_v1", "candle_capture_v1"] = "mt4_bid_v1"
    drawing: DrawingExit | None = None
    dynamic: CompositeATR | None = None
    capture: CandleCapture | None = None
    threshold: Price | None = None

    @model_validator(mode="after")
    def threshold_required(self):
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
    requires_break_even: bool = False
    module: Literal["entry", "protection", "add", "exit"] | None = None
    rule_id: Identifier | None = None
    trigger: Identifier | None = None
    targets: list[Identifier] = Field(default_factory=list, max_length=30)
    priority: int = Field(default=0, ge=0, le=100)
    occurrences: Literal[1] = 1
    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    after: str | None = None
    condition: Condition = Field(default_factory=Condition)
    intent: Action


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


class PlanSpec(Input):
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
    expires_at: int = Field(gt=0)
    entry_deadline: int | None = Field(default=None, gt=0)
    max_account_risk_usd: Price
    notify_ntfy: bool = False
    steps: list[Step] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def ordered_steps(self):
        if self.entry_deadline and self.entry_deadline > self.expires_at:
            raise ValueError("Entry deadline must not exceed management expiry")
        if self.schema_version == 1:
            if self.model_fields_set & {"idea", "group_external", "external", "takeover", "positions", "group_budget_usd", "add_deadline", "max_adds"} or any(
                st.model_fields_set & {"requires_break_even", "module", "rule_id", "trigger", "targets", "priority", "occurrences"}
                for st in self.steps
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
            if self.add_deadline and self.add_deadline > self.expires_at:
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
        seen = set()
        entries = {"holding": self.attached.symbol} if self.attached else {}
        entries.update({k: v.symbol for k, v in self.external.items()})
        fractions = {}
        capture_steps = []
        for step in self.steps:
            if step.id in seen or (step.after is not None and step.after not in seen):
                raise ValueError("Unique ordered step IDs and earlier dependencies required")
            if self.attached and (step.id == "holding" or step.intent.position_step != "holding"
                                  or step.condition.kind not in {"at_or_above", "at_or_below"}):
                raise ValueError("An attached plan may only manage its confirmed holding")
            fixed_stop = step.module == "protection" and step.intent.sl is not None and Decimal(step.intent.sl) > 0
            if step.module != "add" and step.condition.kind in {"at_or_above", "at_or_below"} and (
                    not step.intent.position_step or (step.intent.action != "close" and
                    step.intent.sl_policy != "entry_break_even_v1" and not fixed_stop) or step.intent.tp is not None
                    or step.intent.price is not None):
                raise ValueError("Level actions require managed exit or break-even")
            seen.add(step.id)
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
            if step.intent.pending_until is not None:
                raise ValueError("Native deadlines are derived from the approved plan")
            if step.condition.capture:
                capture_steps.append(step)
                if (step.after or step.intent.tp is not None or step.intent.action != "open" or step.intent.entry_policy != "candle_capture_v1" or
                        step.intent.order_type != "sell_stop" or step.intent.position_step):
                    raise ValueError("Candle capture requires one standalone dynamic short entry")
            elif step.intent.entry_policy == "candle_capture_v1":
                raise ValueError("Candle capture entry policy requires a versioned candle capture condition")
            if step.condition.kind == "expiry" and step.intent.action != "cancel":
                raise ValueError("Expiry steps may only cancel an unfilled pending order")
            if step.intent.action == "open":
                entries[step.id] = step.intent.symbol
            if step.intent.position_step:
                ref = step.intent.position_step
                if ref in self.positions:
                    entries.setdefault(ref, step.intent.symbol)
                if ref not in entries or ref == step.id:
                    raise ValueError("Position reference must name an earlier approved opening step")
                if entries[ref] != step.intent.symbol:
                    raise ValueError("Exit symbol must match its opening step")
                if step.intent.original_fraction is not None:
                    for target in step.targets or [ref]:
                        fractions[target] = fractions.get(target, Decimal(0)) + Decimal(step.intent.original_fraction)
                        if fractions[target] > 1:
                            raise ValueError("Original-position exit responsibilities cannot exceed one")
        if capture_steps and (len(capture_steps) != 1 or len(entries) != 1):
            raise ValueError("A candle capture plan contains exactly one entry opportunity")
        if Decimal(self.max_account_risk_usd) <= 0:
            raise ValueError("Positive cumulative account risk limit required")
        return self


class AccountQuery(Input):
    account_id: Identifier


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


class SavePlan(AccountQuery):
    idempotency_key: Identifier
    plan_id: Identifier | None = None
    expected_version: int = Field(ge=0)
    spec: PlanSpec


class DirectOpen(AccountQuery):
    idempotency_key: Identifier
    symbol: Literal["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"]
    order_type: Literal["buy", "sell"]
    sl: Price
    tp: Price | None = None


class RefreshEntry(PlanQuery):
    version: int = Field(gt=0)
    idempotency_key: Identifier


class ApprovePlan(PlanQuery):
    impact_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    version: int = Field(gt=0)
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
    version: int = Field(gt=0)
    control: Literal["activate", "pause_entries", "stop_management", "archive"]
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
    account_id: Identifier
    id: str = Field(min_length=64, max_length=64)


class PlanHistoryQuery(Input):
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
