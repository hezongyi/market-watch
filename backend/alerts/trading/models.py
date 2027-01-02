"""Additive trading tables; JSON facts contain decimal strings, never floats."""

from sqlalchemy import (
    JSON,
    BigInteger,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..storage import Base, now_ms, uid


class Account(Base):
    __tablename__ = "trading_accounts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    identity: Mapped[dict] = mapped_column(JSON)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    generation: Mapped[int] = mapped_column(default=0)
    enabled: Mapped[bool] = mapped_column(default=False)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    observed_at: Mapped[int | None] = mapped_column(BigInteger)
    sequence: Mapped[int] = mapped_column(BigInteger, default=0)


class Grant(Base):
    __tablename__ = "trading_grants"
    agent_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), primary_key=True)
    write: Mapped[bool] = mapped_column(default=False)


class Plan(Base):
    __tablename__ = "trading_plans"
    __table_args__ = (UniqueConstraint("account_id", "id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), index=True)
    version: Mapped[int] = mapped_column(default=0)
    approved_version: Mapped[int | None]
    state: Mapped[str] = mapped_column(String(24), default="draft")


class Revision(Base):
    __tablename__ = "trading_revisions"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "plan_id"], ["trading_plans.account_id", "trading_plans.id"]),
    )
    plan_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[str] = mapped_column(String(36))
    spec: Mapped[dict] = mapped_column(JSON)
    digest: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    approved_at: Mapped[int | None] = mapped_column(BigInteger)


class Command(Base):
    __tablename__ = "trading_commands"
    __table_args__ = (
        UniqueConstraint("account_id","id",name="uq_trading_commands_account_id"),
        UniqueConstraint("account_id", "request_id"),
        UniqueConstraint("account_id", "plan_id", "version", "step_id"),
        ForeignKeyConstraint(["plan_id", "version"], ["trading_revisions.plan_id", "trading_revisions.version"]),
        ForeignKeyConstraint(["account_id", "plan_id"], ["trading_plans.account_id", "trading_plans.id"]),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), index=True)
    request_id: Mapped[str] = mapped_column(String(100))
    plan_id: Mapped[str] = mapped_column(String(36))
    version: Mapped[int]
    step_id: Mapped[str] = mapped_column(String(40))
    intent_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(24), default="accepted")
    generation: Mapped[int | None]
    expires_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    result: Mapped[dict | None] = mapped_column(JSON)


class Event(Base):
    __tablename__ = "trading_events"
    __table_args__ = (UniqueConstraint("account_id", "source_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), index=True)
    source_key: Mapped[str] = mapped_column(String(160))
    plan_id: Mapped[str | None] = mapped_column(String(36), index=True)
    command_id: Mapped[str | None] = mapped_column(ForeignKey("trading_commands.id"))
    kind: Mapped[str] = mapped_column(String(40))
    occurred_at: Mapped[int | None] = mapped_column(BigInteger)
    observed_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    payload: Mapped[dict] = mapped_column(JSON)


class PlanOrderReference(Base):
    """Evidence that a plan refers to one broker trade lifecycle."""
    __tablename__ = "trading_plan_order_references"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "plan_id"], ["trading_plans.account_id", "trading_plans.id"]),
        Index("ix_trading_plan_order_ref_identity", "account_id", "ticket", "symbol", "opened"),
        Index("ix_trading_plan_order_ref_plan", "account_id", "plan_id", "opened"),
    )
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), index=True)
    plan_id: Mapped[str] = mapped_column(String(36))
    step_id: Mapped[str | None] = mapped_column(String(40))
    ticket: Mapped[str] = mapped_column(String(100))
    symbol: Mapped[str] = mapped_column(String(80))
    order_type: Mapped[str | None] = mapped_column(String(24))
    opened: Mapped[str | None] = mapped_column(String(24))
    relation: Mapped[str] = mapped_column(String(24))
    evidence_kind: Mapped[str] = mapped_column(String(40))
    evidence_id: Mapped[str] = mapped_column(String(100))
    linked_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class Request(Base):
    __tablename__ = "trading_requests"
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    intent_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)


class ConditionState(Base):
    __tablename__ = "trading_condition_states"
    __table_args__ = (
        ForeignKeyConstraint(["plan_id", "version"], ["trading_revisions.plan_id", "trading_revisions.version"]),
    )
    plan_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    step_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    evidence: Mapped[dict] = mapped_column(JSON)


class EquityYear(Base):
    __tablename__ = "trading_equity_years"
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), primary_key=True)
    year: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[int] = mapped_column(BigInteger)
    peak_at: Mapped[int] = mapped_column(BigInteger)
    peak: Mapped[str] = mapped_column(String(80))
    adjusted_peak: Mapped[str] = mapped_column(String(80))
    paused_at: Mapped[int | None] = mapped_column(BigInteger)
    paused: Mapped[bool] = mapped_column(default=False)
    # Broker balance/credit tickets already included in the peak basis.
    cash_seen: Mapped[dict] = mapped_column(JSON)
    broker_start: Mapped[int | None] = mapped_column(BigInteger)


class EquityHour(Base):
    __tablename__ = "trading_equity_hours"
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), primary_key=True)
    hour: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    captured_at: Mapped[int | None] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    equity: Mapped[str | None] = mapped_column(String(80))
    real_equity: Mapped[str | None] = mapped_column(String(80))
    balance: Mapped[str | None] = mapped_column(String(80))
    free_margin: Mapped[str | None] = mapped_column(String(80))
    reason: Mapped[str | None] = mapped_column(String(120))


class ArchiveOrder(Base):
    __tablename__ = "trading_archive_orders"
    __table_args__ = (UniqueConstraint("account_id","id",name="uq_trading_archive_orders_account_id"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), index=True)
    ticket: Mapped[str] = mapped_column(String(100), index=True)
    kind: Mapped[str] = mapped_column(String(24), index=True)
    symbol: Mapped[str] = mapped_column(String(80))
    opened: Mapped[str | None] = mapped_column(String(24))
    ended: Mapped[str | None] = mapped_column(String(24), index=True)
    facts: Mapped[dict] = mapped_column(JSON)


class ArchiveEvidence(Base):
    __tablename__ = "trading_archive_evidence"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("trading_archive_orders.id"), index=True)
    source: Mapped[str] = mapped_column(String(24))
    locator: Mapped[str] = mapped_column(String(150))
    facts: Mapped[dict] = mapped_column(JSON)


class TradingGroup(Base):
    __tablename__ = "trading_groups"
    __table_args__ = (UniqueConstraint("account_id", "id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"))
    symbol: Mapped[str] = mapped_column(String(32))
    direction: Mapped[str] = mapped_column(String(8))
    budget: Mapped[dict] = mapped_column(JSON, default=dict)
    adds: Mapped[int] = mapped_column(default=0)


class Position(Base):
    __tablename__ = "trading_positions"
    __table_args__ = (
        UniqueConstraint("account_id", "id"),
        UniqueConstraint("account_id", "origin_key"),
        ForeignKeyConstraint(["account_id", "group_id"], ["trading_groups.account_id", "trading_groups.id"]),
        ForeignKeyConstraint(["account_id", "source_plan_id"], ["trading_plans.account_id", "trading_plans.id"]),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(String(36))
    group_id: Mapped[str] = mapped_column(String(36))
    source_plan_id: Mapped[str | None] = mapped_column(String(36))
    origin_key: Mapped[str] = mapped_column(String(100))
    anchor: Mapped[dict] = mapped_column(JSON)
    remaining_lots: Mapped[str] = mapped_column(String(32))
    ticket: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(24), default="open")


class Assignment(Base):
    __tablename__ = "trading_assignments"
    account_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    position_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    generation: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[str] = mapped_column(String(36))
    version: Mapped[int]
    started_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    ended_at: Mapped[int | None] = mapped_column(BigInteger)
    handoff_id: Mapped[str | None] = mapped_column(String(36))
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "position_id"], ["trading_positions.account_id", "trading_positions.id"]),
        ForeignKeyConstraint(["account_id", "plan_id"], ["trading_plans.account_id", "trading_plans.id"]),
        ForeignKeyConstraint(["plan_id", "version"], ["trading_revisions.plan_id", "trading_revisions.version"]),
        Index("uq_current_position_manager", "account_id", "position_id", unique=True,
              postgresql_where=ended_at.is_(None), sqlite_where=ended_at.is_(None)),
    )


class RuleRun(Base):
    __tablename__ = "trading_rule_runs"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "command_id"], ["trading_commands.account_id", "trading_commands.id"],
                             name="fk_rule_runs_command_account", use_alter=True),
        UniqueConstraint("account_id", "rule_id", "target_id", "ordinal"),
        ForeignKeyConstraint(["account_id", "plan_id"], ["trading_plans.account_id", "trading_plans.id"]),
        ForeignKeyConstraint(["plan_id", "version"], ["trading_revisions.plan_id", "trading_revisions.version"]),
        ForeignKeyConstraint(["account_id", "position_id", "generation"],
                             ["trading_assignments.account_id", "trading_assignments.position_id",
                              "trading_assignments.generation"]),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(String(36))
    rule_id: Mapped[str] = mapped_column(String(36))
    target_id: Mapped[str] = mapped_column(String(36))
    ordinal: Mapped[int] = mapped_column(default=1)
    plan_id: Mapped[str] = mapped_column(String(36))
    version: Mapped[int]
    original_version: Mapped[int]
    position_id: Mapped[str | None] = mapped_column(String(36))
    generation: Mapped[int | None]
    command_id: Mapped[str | None] = mapped_column(ForeignKey("trading_commands.id"), unique=True)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)


class PositionOrder(Base):
    __tablename__ = "trading_position_orders"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "archive_id"], ["trading_archive_orders.account_id", "trading_archive_orders.id"],
                             name="fk_position_orders_archive_account", use_alter=True),
        ForeignKeyConstraint(["account_id", "command_id"], ["trading_commands.account_id", "trading_commands.id"],
                             name="fk_position_orders_command_account", use_alter=True),
        ForeignKeyConstraint(["account_id", "position_id"], ["trading_positions.account_id", "trading_positions.id"]),
        UniqueConstraint("account_id", "command_id"),
        UniqueConstraint("account_id", "archive_id"),
        Index("ix_position_ticket_identity", "account_id", "ticket", "symbol", "opened"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    account_id: Mapped[str] = mapped_column(String(36))
    position_id: Mapped[str] = mapped_column(String(36))
    command_id: Mapped[str | None] = mapped_column(ForeignKey("trading_commands.id"))
    archive_id: Mapped[str | None] = mapped_column(ForeignKey("trading_archive_orders.id"))
    ticket: Mapped[str] = mapped_column(String(100))
    previous_ticket: Mapped[str | None] = mapped_column(String(100))
    symbol: Mapped[str] = mapped_column(String(32))
    opened: Mapped[str | None] = mapped_column(String(32))
    facts: Mapped[dict] = mapped_column(JSON)


class TemplateRevision(Base):
    __tablename__ = "trading_template_revisions"
    account_id: Mapped[str] = mapped_column(ForeignKey("trading_accounts.id"), primary_key=True)
    template_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    author: Mapped[str] = mapped_column(String(80))
    body: Mapped[dict] = mapped_column(JSON)
    archived: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class PlanControl(Base):
    __tablename__ = "trading_plan_controls"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "plan_id"], ["trading_plans.account_id", "trading_plans.id"]),
    )
    plan_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(36), index=True)
    sequence: Mapped[int] = mapped_column(BigInteger, default=0)
    facts: Mapped[dict] = mapped_column(JSON, default=dict)


class WorkflowReceipt(Base):
    __tablename__ = "trading_workflow_receipts"
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "key"], ["trading_requests.account_id", "trading_requests.key"]),
    )
    account_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    subject: Mapped[str] = mapped_column(String(80))
    operation: Mapped[str] = mapped_column(String(50))


class Simulation(Base):
    """Only opaque sandbox checkpoints, projected views and operation receipts."""
    __tablename__ = "oms_simulations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner: Mapped[str] = mapped_column(String(100))
    version: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20))
    checkpoint: Mapped[dict] = mapped_column(JSON)
    view: Mapped[dict] = mapped_column(JSON)
    receipts: Mapped[dict] = mapped_column(JSON)


class Validation(Base):
    """One validation job, with immutable inputs and separately expirable evidence."""
    __tablename__ = "oms_validations"
    __table_args__ = (
        UniqueConstraint("owner", "account_id", "request_key"),
        Index("uq_validation_active_account","account_id",unique=True,
              postgresql_where=text("status IN ('queued','running')"),
              sqlite_where=text("status IN ('queued','running')")),
    )
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=uid)
    owner: Mapped[str] = mapped_column(String(100))
    account_id: Mapped[str] = mapped_column(String(36),index=True)
    request_key: Mapped[str] = mapped_column(String(100))
    intent: Mapped[str] = mapped_column(String(64))
    plan_id: Mapped[str|None] = mapped_column(String(36))
    mode: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[int] = mapped_column(BigInteger,default=now_ms)
    updated_at: Mapped[int] = mapped_column(BigInteger,default=now_ms)
    frozen: Mapped[dict] = mapped_column(JSON)
    report: Mapped[dict] = mapped_column(JSON)
