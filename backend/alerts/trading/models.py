"""Additive trading tables; JSON facts contain decimal strings, never floats."""

from sqlalchemy import (
    JSON,
    BigInteger,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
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
