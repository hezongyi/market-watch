import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    Sequence,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.orm import Session as ORMSession

from .config import settings
from .domain import Candle, Rule, State

_simulation_clock = ContextVar("simulation_clock", default=None)


def now_ms():
    if (clock := _simulation_clock.get()) is not None:
        return clock.at
    return int(datetime.now(UTC).timestamp() * 1000)


def ms(value: datetime):
    return int(value.timestamp() * 1000)


def instant(value: int):
    return datetime.fromtimestamp(value / 1000, UTC)


def uid():
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class Instrument(Base):
    __tablename__ = "instruments"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    label: Mapped[str]
    source: Mapped[str] = mapped_column(default="dukascopy")
    symbol: Mapped[str]
    basis: Mapped[str] = mapped_column(default="bid")
    calendar: Mapped[str]
    calendar_profile: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    precision: Mapped[int]
    quality: Mapped[str] = mapped_column(default="waiting")
    last_received: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str | None]
    enabled: Mapped[bool] = mapped_column(default=True, server_default="true")


class MarketDataset(Base):
    __tablename__ = "market_datasets"
    asset_class: Mapped[str] = mapped_column(String(16), default="unspecified", server_default="unspecified")
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), unique=True)
    logical_symbol: Mapped[str] = mapped_column(String(10))
    identity: Mapped[dict] = mapped_column(JSON)
    volume_kind: Mapped[str] = mapped_column(String(20))
    volume_unit: Mapped[str | None] = mapped_column(String(40))


class SourceSeries(Base):
    __tablename__ = "market_source_series"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    identity: Mapped[dict] = mapped_column(JSON)


class DatasetSource(Base):
    __tablename__ = "market_dataset_sources"
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("market_source_series.id"), index=True)


class DatasetFrameSource(Base):
    __tablename__ = "market_dataset_frame_sources"
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(4), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("market_source_series.id"), index=True)


class SourceBlob(Base):
    __tablename__ = "market_source_blobs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("market_source_series.id"), index=True)
    checksum: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)


class SourceFetch(Base):
    __tablename__ = "market_source_fetches"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("market_source_series.id"), index=True)
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    checkpoint: Mapped[int | None] = mapped_column(BigInteger)
    content_id: Mapped[str | None] = mapped_column(ForeignKey("market_source_blobs.id"))
    observed_at: Mapped[int | None] = mapped_column(BigInteger)
    fetched_at: Mapped[int] = mapped_column(BigInteger, default=0)
    result: Mapped[str | None] = mapped_column(String(20))
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)


class SourceMinuteRevision(Base):
    __tablename__ = "market_source_minute_revisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    source_id: Mapped[str] = mapped_column(ForeignKey("market_source_series.id"), index=True)
    start: Mapped[int] = mapped_column(BigInteger, index=True)
    data: Mapped[dict] = mapped_column(JSON)
    observed_at: Mapped[int] = mapped_column(BigInteger)
    received_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class SourceMinute(Base):
    __tablename__ = "market_source_minutes"
    source_id: Mapped[str] = mapped_column(ForeignKey("market_source_series.id"), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_source_minute_revisions.id"))
    last_observed_at: Mapped[int] = mapped_column(BigInteger)


class HistoryVersion(Base):
    __tablename__ = "market_history_versions"
    # Older rows have no recorded mutation time; never backfill a guessed value.
    updated_at: Mapped[int | None] = mapped_column(BigInteger, onupdate=now_ms)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), index=True)
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    cursor: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    published_at: Mapped[int | None] = mapped_column(BigInteger)
    manifest: Mapped[dict] = mapped_column(JSON, default=dict)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    next_at: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(String(40))


class HistoryChunk(Base):
    __tablename__ = "market_history_chunks"
    __table_args__ = (UniqueConstraint("version_id", "timeframe", "start",
                                       name="uq_history_chunk_version_frame_start"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"), index=True)
    timeframe: Mapped[str] = mapped_column(String(4), default="M1", server_default="M1")
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    observed_at: Mapped[int] = mapped_column(BigInteger)
    count: Mapped[int]
    checksum: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    # Old inline chunks remain valid. New chunks reference source-isolated,
    # immutable content; lookup verifies existence and checksum on every read.
    content_id: Mapped[str | None] = mapped_column(String(64), index=True)
    result: Mapped[str] = mapped_column(String(20))
    unknown: Mapped[list] = mapped_column(JSON, default=list)


class HistoryReadAttempt(Base):
    """Durable bounded M1 read facts, including failures before later success."""
    __tablename__ = "market_history_read_attempts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"), index=True)
    timeframe: Mapped[str] = mapped_column(String(4), default="M1", server_default="M1")
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    started_at: Mapped[int] = mapped_column(BigInteger)
    finished_at: Mapped[int | None] = mapped_column(BigInteger)
    read_kind: Mapped[str] = mapped_column(String(24), default="pending")
    result: Mapped[str] = mapped_column(String(40), default="started")
    checkpoint: Mapped[int | None] = mapped_column(BigInteger)
    observed_at: Mapped[int | None] = mapped_column(BigInteger)
    observations: Mapped[int | None] = mapped_column()
    accepted: Mapped[bool] = mapped_column(default=False)


class DatasetMaintenance(Base):
    __tablename__ = "market_dataset_maintenance"
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), primary_key=True)
    target_start: Mapped[int] = mapped_column(BigInteger)
    timeframes: Mapped[list] = mapped_column(JSON)
    frame_plan: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    daily_minute: Mapped[int] = mapped_column(default=15)
    overlap_minutes: Mapped[int] = mapped_column(default=2880)
    frequency: Mapped[str] = mapped_column(String(16), default="daily")
    paused: Mapped[bool] = mapped_column(default=False)
    archived: Mapped[bool] = mapped_column(default=False)
    next_at: Mapped[int] = mapped_column(BigInteger)
    latest_version_id: Mapped[str | None] = mapped_column(ForeignKey("market_history_versions.id"))
    active_version_id: Mapped[str | None] = mapped_column(ForeignKey("market_history_versions.id"))
    last_attempt: Mapped[int | None] = mapped_column(BigInteger)
    last_success: Mapped[int | None] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class HistoryRun(Base):
    __tablename__ = "market_history_runs"
    # Older rows have no recorded mutation time; never backfill a guessed value.
    updated_at: Mapped[int | None] = mapped_column(BigInteger, onupdate=now_ms)
    __table_args__ = (UniqueConstraint("dataset_id", "request_id"),)
    version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), index=True)
    request_id: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    parent_version_id: Mapped[str | None] = mapped_column(ForeignKey("market_history_versions.id"))
    refresh_start: Mapped[int] = mapped_column(BigInteger)
    refresh_end: Mapped[int] = mapped_column(BigInteger)
    desired_state: Mapped[str] = mapped_column(String(16), default="running")
    completed_at: Mapped[int | None] = mapped_column(BigInteger)


class HistoryFrameRun(Base):
    """Per-input checkpoints under the existing version lease; no extra queue."""

    __tablename__ = "market_history_frame_runs"
    version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(4), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("market_source_series.id"))
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    cursor: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    retry_at: Mapped[int] = mapped_column(BigInteger, default=0)
    observed_at: Mapped[int | None] = mapped_column(BigInteger)
    last_success: Mapped[int | None] = mapped_column(BigInteger)
    inherited_version_id: Mapped[str | None] = mapped_column(ForeignKey("market_history_versions.id"))
    error: Mapped[str | None] = mapped_column(String(40))
    facts: Mapped[dict] = mapped_column(JSON, default=dict)


class HistoryArtifact(Base):
    __tablename__ = "market_history_artifacts"
    # Older rows have no recorded mutation time; never backfill a guessed value.
    updated_at: Mapped[int | None] = mapped_column(BigInteger, onupdate=now_ms)
    __table_args__ = (UniqueConstraint("version_id", "timeframe"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"), index=True)
    timeframe: Mapped[str] = mapped_column(String(4))
    rule_version: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    cursor: Mapped[int] = mapped_column(BigInteger)
    accumulator: Mapped[dict] = mapped_column(JSON, default=dict)
    count: Mapped[int] = mapped_column(default=0)
    complete_count: Mapped[int] = mapped_column(default=0)
    manifest: Mapped[dict] = mapped_column(JSON, default=dict)
    published_at: Mapped[int | None] = mapped_column(BigInteger)


class HistoryArtifactBlock(Base):
    __tablename__ = "market_history_artifact_blocks"
    __table_args__ = (UniqueConstraint("artifact_id", "start"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    artifact_id: Mapped[str] = mapped_column(ForeignKey("market_history_artifacts.id"), index=True)
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    count: Mapped[int]
    checksum: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    # References always point directly to an inline block, never to a chain.
    source_block_id: Mapped[str | None] = mapped_column(
        ForeignKey("market_history_artifact_blocks.id", name="fk_artifact_block_source"), index=True)
    input_count: Mapped[int | None] = mapped_column(BigInteger)
    complete_count: Mapped[int | None]


class HistoryReclamation(Base):
    """Retained identity/manifest tombstone after unreferenced payload deletion."""
    __tablename__ = "market_history_reclamations"
    version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(100))
    reclaimed_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class DatasetReclamation(Base):
    __tablename__ = "market_dataset_reclamations"
    __table_args__ = (UniqueConstraint("dataset_id", "request_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), index=True)
    request_id: Mapped[str] = mapped_column(String(100))
    reclaimed_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    summary: Mapped[dict] = mapped_column(JSON)


class PricingOwner(Base):
    __tablename__ = "market_pricing_owners"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    token: Mapped[str | None] = mapped_column(String(36))
    expires: Mapped[int] = mapped_column(BigInteger, default=0)
    epoch: Mapped[int] = mapped_column(default=0)
    connected_at: Mapped[int] = mapped_column(BigInteger, default=0)
    next_at: Mapped[int] = mapped_column(BigInteger, default=0)
    failures: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(String(32))


class RealtimeMapping(Base):
    __tablename__ = "market_realtime_mappings"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), index=True)
    target_dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"))
    permission_scope: Mapped[str] = mapped_column(String(80))
    match: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class RealtimeMappingNote(Base):
    """Append-only explanatory revisions, independent of runtime identity."""
    __tablename__ = "market_realtime_mapping_notes"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    mapping_id: Mapped[str] = mapped_column(ForeignKey("market_realtime_mappings.id"), index=True)
    version: Mapped[int] = mapped_column()
    content: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    __table_args__ = (UniqueConstraint("mapping_id", "version"),)


class MarketComposite(Base):
    __tablename__ = "market_composites"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), unique=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), index=True)
    mapping_id: Mapped[str] = mapped_column(ForeignKey("market_realtime_mappings.id"))
    permission_scope: Mapped[str] = mapped_column(String(80))
    rules: Mapped[dict] = mapped_column(JSON)
    active_revision_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class CompositeRevision(Base):
    __tablename__ = "market_composite_revisions"
    __table_args__ = (UniqueConstraint("composite_id", "request_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    composite_id: Mapped[str] = mapped_column(ForeignKey("market_composites.id"), index=True)
    history_version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"))
    mapping_id: Mapped[str] = mapped_column(ForeignKey("market_realtime_mappings.id"))
    parent_revision_id: Mapped[str | None] = mapped_column(String(36))
    seam: Mapped[int] = mapped_column(BigInteger)
    rules: Mapped[dict] = mapped_column(JSON)
    request_id: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    activated_at: Mapped[int | None] = mapped_column(BigInteger)


class CompositePreparation(Base):
    __tablename__ = "market_composite_preparations"
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    cursor: Mapped[int] = mapped_column(BigInteger)
    cutoff: Mapped[int] = mapped_column(BigInteger)
    confirmed_end: Mapped[int] = mapped_column(BigInteger, default=0)
    input_revision: Mapped[int] = mapped_column(BigInteger, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    next_at: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(String(40))
    state: Mapped[dict] = mapped_column(JSON, default=dict)


class CompositeRevisionChange(Base):
    __tablename__ = "market_composite_revision_changes"
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(1000))
    manifest: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class CompositeActivation(Base):
    __tablename__ = "market_composite_activations"
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), primary_key=True)
    previous_revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"))
    request_id: Mapped[str] = mapped_column(String(100))
    input_revision: Mapped[int] = mapped_column(BigInteger)
    event_boundary: Mapped[int] = mapped_column(BigInteger)
    at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    evidence: Mapped[dict] = mapped_column(JSON)


@event.listens_for(CompositeRevisionChange, "before_update")
@event.listens_for(CompositeRevisionChange, "before_delete")
@event.listens_for(CompositeActivation, "before_update")
@event.listens_for(CompositeActivation, "before_delete")
def immutable_composite_change(mapper, connection, target):
    raise ValueError("Composite revision requests and activation evidence are immutable")


class CompositeInputEvent(Base):
    __tablename__ = "market_composite_input_events"
    __table_args__ = (UniqueConstraint("revision_id", "input_revision"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), index=True)
    input_revision: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    input_manifest: Mapped[dict] = mapped_column(JSON)


class CompositeMinute(Base):
    __tablename__ = "market_composite_minutes"
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source_revision_id: Mapped[str] = mapped_column(ForeignKey("market_source_minute_revisions.id"))


class CompositeMinuteInput(Base):
    __tablename__ = "market_composite_minute_inputs"
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    input_revision: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("market_composite_input_events.id"), index=True)
    source_revision_id: Mapped[str] = mapped_column(ForeignKey("market_source_minute_revisions.id"))


class CompositeAggregateTask(Base):
    __tablename__ = "market_composite_aggregate_tasks"
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(4), primary_key=True)
    applied_input_revision: Mapped[int] = mapped_column(BigInteger, default=-1)
    offset: Mapped[int] = mapped_column(default=0)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    next_at: Mapped[int] = mapped_column(BigInteger, default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(String(40))
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class CompositeAggregateBar(Base):
    __tablename__ = "market_composite_aggregate_bars"
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(4), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    input_revision: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    data: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class FixedIndicatorRun(Base):
    __tablename__ = "market_fixed_indicator_runs"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    group_key: Mapped[str] = mapped_column(String(64), index=True)
    history_version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"), index=True)
    revision_id: Mapped[str | None] = mapped_column(ForeignKey("market_composite_revisions.id"), index=True)
    timeframe: Mapped[str] = mapped_column(String(4))
    spec: Mapped[dict] = mapped_column(JSON)
    algorithm: Mapped[str] = mapped_column(String(40))
    input_revision: Mapped[int] = mapped_column(BigInteger)
    target_end: Mapped[int] = mapped_column(BigInteger)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("market_fixed_indicator_runs.id"))
    prefix_end: Mapped[int] = mapped_column(BigInteger, default=0)
    cursor: Mapped[int] = mapped_column(BigInteger, default=0)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    next_at: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(String(40))
    attempts: Mapped[int] = mapped_column(default=0)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class IndicatorDemand(Base):
    """Expiring consumer priority, independently of immutable shared outputs."""
    __tablename__ = 'market_indicator_demands'
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client: Mapped[str] = mapped_column(String(64), index=True)
    consumer: Mapped[str] = mapped_column(String(100))
    run_id: Mapped[str | None] = mapped_column(ForeignKey('market_fixed_indicator_runs.id', ondelete='CASCADE'), index=True)
    snapshot_id: Mapped[str | None] = mapped_column(ForeignKey('market_display_snapshots.id', ondelete='CASCADE'))
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    purpose: Mapped[str] = mapped_column(String(12))
    generation: Mapped[int] = mapped_column(BigInteger)
    released: Mapped[bool] = mapped_column(Boolean,default=False)
    expires: Mapped[int] = mapped_column(BigInteger, index=True)


class IndicatorSchedule(Base):
    __tablename__ = 'market_indicator_schedule'
    kind: Mapped[str] = mapped_column(String(12), primary_key=True)
    turn: Mapped[int] = mapped_column(BigInteger, default=0)


class FixedIndicatorBlock(Base):
    __tablename__ = "market_fixed_indicator_blocks"
    run_id: Mapped[str] = mapped_column(ForeignKey("market_fixed_indicator_runs.id"), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    end: Mapped[int] = mapped_column(BigInteger)
    checkpoint: Mapped[dict] = mapped_column(JSON)
    checksum: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)


class CompositeReadAttempt(Base):
    __tablename__ = "market_composite_read_attempts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), index=True)
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    started_at: Mapped[int] = mapped_column(BigInteger)
    finished_at: Mapped[int | None] = mapped_column(BigInteger)
    result: Mapped[str] = mapped_column(String(40), default="started")
    read_kind: Mapped[str] = mapped_column(String(24), default="pending")
    checkpoint: Mapped[int | None] = mapped_column(BigInteger)
    observed_at: Mapped[int | None] = mapped_column(BigInteger)
    observations: Mapped[int | None]
    accepted: Mapped[bool] = mapped_column(default=False)


class LiveState(Base):
    __tablename__ = "market_live_states"
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), primary_key=True)
    epoch: Mapped[int] = mapped_column(default=0)
    revision: Mapped[int] = mapped_column(BigInteger, default=0)
    connection: Mapped[str] = mapped_column(String(20), default="disconnected")
    heartbeat_at: Mapped[int] = mapped_column(BigInteger, default=0)
    quote: Mapped[dict] = mapped_column(JSON, default=dict)
    forming: Mapped[dict] = mapped_column(JSON, default=dict)
    confirmed_end: Mapped[int] = mapped_column(BigInteger, default=0)
    recovery_cursor: Mapped[int] = mapped_column(BigInteger, default=0)
    recovery_started: Mapped[int] = mapped_column(BigInteger, default=0)
    ready: Mapped[bool] = mapped_column(default=False)
    next_confirm_at: Mapped[int] = mapped_column(BigInteger, default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(String(32))
    received_at: Mapped[int] = mapped_column(BigInteger, default=0)


class PriceAlertStream(Base):
    """Transactional dataset sequence and durable retention boundary."""
    __tablename__ = "price_alert_streams"
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    trimmed_through: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    trimmed_start: Mapped[int | None] = mapped_column(BigInteger)
    trimmed_end: Mapped[int | None] = mapped_column(BigInteger)
    registered_at: Mapped[int] = mapped_column(BigInteger)
    last_event_key: Mapped[str | None] = mapped_column(String(128))
    last_mode: Mapped[str | None] = mapped_column(String(24))
    last_epoch: Mapped[int | None] = mapped_column(BigInteger)
    last_received_at: Mapped[int | None] = mapped_column(BigInteger)
    interrupted: Mapped[bool] = mapped_column(default=False, server_default="false")


class PriceAlertInput(Base):
    """Bounded exact observations; sequence is distinct from event time."""
    __tablename__ = "price_alert_inputs"
    __table_args__ = (Index("ix_price_alert_inputs_received", "received_at", "dataset_id"),)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("price_alert_streams.dataset_id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))
    price: Mapped[str | None] = mapped_column(String(100))
    occurred_at: Mapped[int] = mapped_column(BigInteger)
    received_at: Mapped[int] = mapped_column(BigInteger)
    mode: Mapped[str] = mapped_column(String(24))
    epoch: Mapped[int] = mapped_column(BigInteger)
    event_key: Mapped[str] = mapped_column(String(128))
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)


class ObservedMinute(Base):
    """Accepted display observations; epoch fragments never claim confirmation."""
    __tablename__ = "market_observed_minutes"
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    epoch: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    content: Mapped[dict] = mapped_column(JSON)
    observed_at: Mapped[int] = mapped_column(BigInteger)
    sequence: Mapped[int] = mapped_column(BigInteger)


class DisplaySnapshot(Base):
    __tablename__ = 'market_display_snapshots'
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey('market_composite_revisions.id'), index=True)
    timeframe: Mapped[str] = mapped_column(String(4))
    input_revision: Mapped[int] = mapped_column(BigInteger)
    content: Mapped[dict] = mapped_column(JSON)
    expires_at: Mapped[int] = mapped_column(BigInteger, index=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger)


class DisplayIndicatorTask(Base):
    __tablename__ = 'market_display_indicator_tasks'
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey('market_display_snapshots.id', ondelete='CASCADE'), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey('market_fixed_indicator_runs.id', ondelete='CASCADE'))
    affected: Mapped[int] = mapped_column(BigInteger)
    cursor: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[dict] = mapped_column(JSON)
    dependent: Mapped[bool] = mapped_column(default=False)
    output: Mapped[bytes] = mapped_column(LargeBinary)
    presentation: Mapped[dict | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default='pending', index=True)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    next_at: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(String(64))


class LiveMinute(Base):
    __tablename__ = "market_live_minutes"
    __table_args__ = (UniqueConstraint("dataset_id", "start"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("market_datasets.id"), index=True)
    start: Mapped[int] = mapped_column(BigInteger, index=True)
    expected: Mapped[bool | None]
    expectation: Mapped[str] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(default=0)
    failures: Mapped[int] = mapped_column(default=0)
    last_result: Mapped[str] = mapped_column(String(32), default="pending")
    confirmed_at: Mapped[int | None] = mapped_column(BigInteger)
    first_attempt: Mapped[int] = mapped_column(BigInteger)
    last_attempt: Mapped[int] = mapped_column(BigInteger)
    quote_count: Mapped[int] = mapped_column(default=0)
    age_histogram: Mapped[dict] = mapped_column(JSON, default=dict)
    max_interarrival: Mapped[int] = mapped_column(BigInteger, default=0)


@event.listens_for(ORMSession, "before_flush")
def immutable_dataset_identity(db, flush_context, instances):
    from sqlalchemy import inspect, select

    from .history_retention import guard_reference_writes

    guard_reference_writes(db)
    from .history_artifact_blocks import validate_new_references

    validate_new_references(db)

    # Cover every ORM producer, including manual import, plan retry and volume
    # backfill. Hints share the work transaction and disappear on rollback.
    history_models = (ImportJob, ChartHistoryPlan, VolumeBackfillJob)
    changed = any(isinstance(row, history_models) for row in db.new) or any(
        isinstance(row, history_models) and any(
            inspect(row).attrs[name].history.has_changes()
            for name in ("status", "next_at", "realtime_enabled") if hasattr(row, name))
        for row in db.dirty)
    if changed:
        from .publication_wakeup import HISTORY_CHANNEL, notify
        notify(db, HISTORY_CHANNEL)

    for row in db.deleted:
        if isinstance(row, (SourceMinuteRevision, CompositeInputEvent, SourceMinute, CompositeMinute,
                            CompositeReadAttempt, CompositeMinuteInput, CompositeAggregateBar,
                            FixedIndicatorRun, FixedIndicatorBlock)):
            raise ValueError("Confirmed minute inputs and audit cannot be deleted by runtime writers")
        if isinstance(row, (HistoryChunk, HistoryVersion, SourceBlob, HistoryArtifactBlock, HistoryArtifact,
                            HistoryReclamation, DatasetReclamation, HistoryReadAttempt, HistoryFrameRun)):
            raise ValueError("Historical snapshots cannot be deleted by runtime writers")
        if isinstance(row, (MarketDataset, SourceSeries, DatasetSource, DatasetFrameSource)):
            raise ValueError("Explicit dataset/source bindings cannot be removed by runtime writers")
        if isinstance(row, (RealtimeMapping, RealtimeMappingNote, MarketComposite, CompositeRevision)):
            raise ValueError("Composite identities and revisions cannot be removed by runtime writers")
        if isinstance(row, Instrument) and db.scalar(
                select(MarketDataset.id).where(MarketDataset.instrument_id == row.id)):
            raise ValueError("Bound dataset instruments cannot be removed by runtime writers")
    for row in db.dirty:
        state = inspect(row)
        if isinstance(row, HistoryFrameRun):
            parent = db.get(HistoryVersion, row.version_id)
            status = inspect(parent).attrs.status.history if parent else None
            frozen = parent and ("published" in status.deleted or
                parent.status == "published" and not status.has_changes())
            if frozen and any(attr.history.has_changes() for attr in state.attrs):
                raise ValueError("Published period checkpoints are immutable")
            if any(state.attrs[key].history.has_changes() for key in (
                    "version_id", "timeframe", "source_id", "start", "end", "inherited_version_id")):
                raise ValueError("Historical period input identity is immutable")
        if isinstance(row, (SourceMinuteRevision, CompositeInputEvent, CompositeMinuteInput, CompositeAggregateBar, FixedIndicatorBlock)) and any(
                attr.history.has_changes() for attr in state.attrs):
            raise ValueError("Confirmed minute revisions and input audit are immutable")
        if isinstance(row, FixedIndicatorRun) and any(state.attrs[key].history.has_changes() for key in (
                "id", "group_key", "history_version_id", "revision_id", "timeframe", "spec", "algorithm",
                "input_revision", "target_end", "parent_id", "prefix_end")):
            raise ValueError("Fixed indicator input and inherited prefix are immutable")
        if isinstance(row, CompositeAggregateTask) and any(state.attrs[key].history.has_changes()
                for key in ("revision_id", "timeframe")):
            raise ValueError("Composite aggregation task identity is immutable")
        if isinstance(row, (SourceMinute, CompositeMinute)) and any(
                state.attrs[key].history.has_changes() for key in (
                    ("source_id", "start") if isinstance(row, SourceMinute) else ("revision_id", "start"))):
            raise ValueError("Confirmed minute head identity is immutable")
        if isinstance(row, (RealtimeMapping, RealtimeMappingNote)) and any(attr.history.has_changes() for attr in state.attrs):
            raise ValueError("Realtime mappings are immutable; save a new mapping version")
        if isinstance(row, MarketComposite) and any(state.attrs[key].history.has_changes() for key in (
                "id", "instrument_id", "dataset_id", "mapping_id", "permission_scope", "rules", "created_at")):
            raise ValueError("Composite definitions are immutable")
        if isinstance(row, CompositeRevision) and any(state.attrs[key].history.has_changes() for key in (
                "id", "composite_id", "history_version_id", "mapping_id", "parent_revision_id", "seam", "rules",
                "request_id", "created_at")):
            raise ValueError("Composite baseline, seam and rules are immutable")
        if isinstance(row, CompositePreparation) and any(state.attrs[key].history.has_changes()
                for key in ("revision_id", "cutoff")):
            raise ValueError("Composite preparation revision and cutoff are immutable")
        if isinstance(row, (HistoryReadAttempt, CompositeReadAttempt)):
            previous = state.attrs.finished_at.history
            completed = (bool(previous.deleted and previous.deleted[0] is not None) or
                         not previous.has_changes() and row.finished_at is not None)
            if completed and any(
                        attr.history.has_changes() for attr in state.attrs):
                raise ValueError("Completed historical request evidence is immutable")
            parent_key = "version_id" if isinstance(row, HistoryReadAttempt) else "revision_id"
            if any(state.attrs[key].history.has_changes() for key in (
                    "id", parent_key, "start", "end", "started_at",
                    *(("timeframe",) if isinstance(row, HistoryReadAttempt) else ()))):
                raise ValueError("Historical request identity is immutable")
        if isinstance(row, (HistoryChunk, SourceBlob, HistoryArtifactBlock, HistoryReclamation, DatasetReclamation)) and any(attr.history.has_changes() for attr in state.attrs):
            raise ValueError("Historical snapshot chunks are immutable")
        if isinstance(row, (HistoryVersion, HistoryArtifact)):
            old = state.attrs.status.history.deleted
            if (row.status == "published" and not state.attrs.status.history.has_changes()
                    or "published" in old):
                if any(attr.history.has_changes() for attr in state.attrs):
                    raise ValueError("Published historical versions are immutable")
        if isinstance(row, (MarketDataset, SourceSeries, DatasetSource, DatasetFrameSource)) and any(
            attr.history.has_changes() for attr in state.attrs
        ):
            raise ValueError("Dataset identity is immutable")
        if isinstance(row, Instrument) and any(state.attrs[key].history.has_changes()
                for key in ("id", "source", "symbol", "basis", "calendar", "precision", "calendar_profile")):
            previous_ids = state.attrs.id.history.deleted or [row.id]
            if db.scalar(select(MarketDataset.id).where(
                    MarketDataset.instrument_id.in_(previous_ids))):
                raise ValueError("Bound dataset metadata is immutable; register a new version")


class Bar(Base):
    __tablename__ = "candles"
    __table_args__ = (
        UniqueConstraint("instrument_id", "timeframe", "start"),
        Index("ix_candles_revision_lookup", "instrument_id", "timeframe", "received_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    start: Mapped[int] = mapped_column(BigInteger, index=True)
    end: Mapped[int] = mapped_column(BigInteger, index=True)
    open: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    high: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    low: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    close: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    complete: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(default=1)
    received_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    observed_at: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    volume: Mapped[Decimal | None] = mapped_column(Numeric(38, 18))
    volume_complete: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    volume_received_at: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    volume_revision: Mapped[int] = mapped_column(default=0, server_default="0")

    def candle(self):
        return Candle(
            instant(self.start),
            instant(self.end),
            self.open,
            self.high,
            self.low,
            self.close,
            self.complete,
            self.revision,
            self.volume,
            self.volume_complete,
            True,
        )


class Quote(Base):
    __tablename__ = "quotes"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    at: Mapped[int] = mapped_column(BigInteger)
    bid: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    ask: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    received_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class Watch(Base):
    __tablename__ = "watches"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"))
    name: Mapped[str]
    rule: Mapped[dict] = mapped_column(JSON)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(default="active", index=True)
    armed_at: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    paused_reason: Mapped[str | None]
    warmup_start: Mapped[int | None] = mapped_column(BigInteger)


class CompositeWatchBinding(Base):
    """Fixed strategy input, separate from the legacy domain rule and state."""
    __tablename__ = "market_composite_watch_bindings"
    watch_id: Mapped[str] = mapped_column(ForeignKey("watches.id"), primary_key=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), index=True)
    history_version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"), index=True)
    market_identity: Mapped[dict] = mapped_column(JSON)
    use_history: Mapped[bool] = mapped_column(Boolean)
    health: Mapped[str] = mapped_column(String(16), default="warming")
    health_reason: Mapped[str | None] = mapped_column(String(250))
    runtime: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms, index=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


@event.listens_for(CompositeWatchBinding, "before_update")
def immutable_composite_watch_binding(mapper, connection, target):
    from sqlalchemy import inspect

    state = inspect(target)
    if any(state.attrs[key].history.has_changes() for key in (
            "watch_id", "revision_id", "history_version_id", "market_identity", "use_history", "created_at")):
        raise ValueError("组合策略输入不可变；请保留旧策略并新建规则")


@event.listens_for(CompositeWatchBinding, "before_delete")
def preserve_composite_watch_binding(mapper, connection, target):
    raise ValueError("组合策略输入和引用须保留用于审计")


class CompositeWatchJudgment(Base):
    __tablename__ = "market_composite_watch_judgments"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    watch_id: Mapped[str] = mapped_column(ForeignKey("watches.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), index=True)
    history_version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"))
    input_revision: Mapped[int] = mapped_column(BigInteger)
    event_time: Mapped[int] = mapped_column(BigInteger)
    outcome: Mapped[str] = mapped_column(String(32))
    signal_id: Mapped[str | None] = mapped_column(ForeignKey("signals.id"))
    evidence: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


@event.listens_for(CompositeWatchJudgment, "before_update")
@event.listens_for(CompositeWatchJudgment, "before_delete")
def preserve_composite_watch_judgment(mapper, connection, target):
    raise ValueError("组合策略判断证据不可变")


class ChartAlert(Base):
    """Durable alert owner; browser interests never own this lifecycle."""
    __tablename__ = "chart_alerts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    request_id: Mapped[str] = mapped_column(String(100), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    health: Mapped[str] = mapped_column(String(16), default="warming")
    health_reason: Mapped[str | None] = mapped_column(String(250))
    version: Mapped[int] = mapped_column(default=1)
    control_revision: Mapped[int] = mapped_column(default=1, server_default="1")
    run: Mapped[int] = mapped_column(default=1)
    count: Mapped[int] = mapped_column(default=0)
    max_triggers: Mapped[int] = mapped_column(default=1)
    effective_at: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int | None] = mapped_column(BigInteger)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    runtime: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class ChartAlertAction(Base):
    """Committed lifecycle request identities; retries never repeat transitions."""
    __tablename__ = "chart_alert_actions"
    alert_id: Mapped[str] = mapped_column(ForeignKey("chart_alerts.id"), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class ChartAlertVersion(Base):
    """Immutable configuration and normalized source identity for each revision."""
    __tablename__ = "chart_alert_versions"
    __table_args__ = (UniqueConstraint("alert_id", "version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    alert_id: Mapped[str] = mapped_column(ForeignKey("chart_alerts.id"), index=True)
    version: Mapped[int]
    config: Mapped[dict] = mapped_column(JSON)
    market_identity: Mapped[dict] = mapped_column(JSON)
    dataset_id: Mapped[str | None] = mapped_column(String(64), index=True)
    effective_at: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


@event.listens_for(ChartAlertVersion, "before_update")
@event.listens_for(ChartAlertVersion, "before_delete")
def immutable_chart_alert_version(mapper, connection, target):
    raise ValueError("告警规则版本不可变；请生成新版本并保留历史证据")


class SignalRow(Base):
    __tablename__ = "signals"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    watch_id: Mapped[str | None] = mapped_column(ForeignKey("watches.id"), index=True)
    chart_alert_id: Mapped[str | None] = mapped_column(ForeignKey("chart_alerts.id"), index=True)
    event_key: Mapped[str] = mapped_column(String(100), unique=True, default=uid)
    instrument_id: Mapped[str]
    occurred_at: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    direction: Mapped[str]
    price: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    threshold: Mapped[Decimal] = mapped_column(Numeric(24, 10))
    reason: Mapped[str]
    evidence: Mapped[dict] = mapped_column(JSON)


class CompositeJudgment(Base):
    """Immutable evidence for successful comparisons, including no-event baselines."""
    __tablename__ = "market_composite_judgments"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    alert_version_id: Mapped[str] = mapped_column(ForeignKey("chart_alert_versions.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("market_composite_revisions.id"), index=True)
    history_version_id: Mapped[str] = mapped_column(ForeignKey("market_history_versions.id"))
    input_revision: Mapped[int] = mapped_column(BigInteger)
    event_time: Mapped[int] = mapped_column(BigInteger)
    outcome: Mapped[str] = mapped_column(String(32))
    signal_id: Mapped[str | None] = mapped_column(ForeignKey("signals.id"))
    evidence: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


@event.listens_for(CompositeJudgment, "before_update")
@event.listens_for(CompositeJudgment, "before_delete")
def immutable_composite_judgment(mapper, connection, target):
    raise ValueError("组合判断证据不可变；后续修订不能覆盖当时输入")


@event.listens_for(SignalRow, "before_update")
@event.listens_for(SignalRow, "before_delete")
def immutable_composite_signal(mapper, connection, target):
    from sqlalchemy import inspect

    history = inspect(target).attrs.evidence.history
    documents = [target.evidence, *history.deleted]
    if any(document.get("market_identity", {}).get("series_kind") == "composite" for document in documents):
        raise ValueError("组合事件及判断输入不可变；通知状态单独维护")


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_review_queue", "review_status", "created_at",
              postgresql_where=text("review_status IS NOT NULL"), sqlite_where=text("review_status IS NOT NULL")),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    signal_id: Mapped[str | None] = mapped_column(ForeignKey("signals.id"), unique=True)
    kind: Mapped[str] = mapped_column(String(16), default="signal", server_default="signal")
    payload: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    status: Mapped[str] = mapped_column(default="pending")
    ack_at: Mapped[int | None] = mapped_column(BigInteger)
    ack_hash: Mapped[str | None]
    review_status: Mapped[str | None] = mapped_column(String(16))
    review_session_id: Mapped[str | None] = mapped_column(String(36))
    review_summary: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class Outbox(Base):
    __tablename__ = "outbox"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    notification_id: Mapped[str] = mapped_column(ForeignKey("notifications.id"), unique=True)
    status: Mapped[str] = mapped_column(default="pending", index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    next_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    lease_until: Mapped[int | None] = mapped_column(BigInteger)
    error: Mapped[str | None]
    provider_id: Mapped[str | None]


class Audit(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_kind_at", "kind", "at"),
        Index("ix_audit_events_notice_source_id", "id",
              postgresql_where=text("kind = 'notice_source'"),
              sqlite_where=text("kind = 'notice_source'")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str]
    at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    details: Mapped[dict] = mapped_column(JSON)


class Preference(Base):
    __tablename__ = "preferences"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


class DeliveryAttempt(Base):
    __tablename__ = "delivery_attempts"
    id: Mapped[int] = mapped_column(primary_key=True)
    notification_id: Mapped[str] = mapped_column(ForeignKey("notifications.id"))
    at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    status: Mapped[str]
    details: Mapped[dict] = mapped_column(JSON)


class AckGrant(Base):
    __tablename__ = "ack_grants"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    notification_id: Mapped[str] = mapped_column(ForeignKey("notifications.id"), index=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class Device(Base):
    __tablename__ = "devices"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str]
    token_hash: Mapped[str] = mapped_column(unique=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    last_seen: Mapped[int | None] = mapped_column(BigInteger)
    revoked: Mapped[bool] = mapped_column(default=False)


class DeviceReceipt(Base):
    __tablename__ = "device_receipts"
    __table_args__ = (UniqueConstraint("device_id", "notification_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(ForeignKey("devices.id"))
    notification_id: Mapped[str] = mapped_column(ForeignKey("notifications.id"))
    received_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class ImportJob(Base):
    __tablename__ = "import_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"))
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    cursor: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(default="pending")
    error: Mapped[str | None]
    next_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    attempts: Mapped[int] = mapped_column(default=0)
    lease_until: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    # Lower values run first: recovery=0, manual=10, initial history=50.
    priority: Mapped[int] = mapped_column(default=10, server_default="10")
    chart_plan: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class LoginSession(Base):
    __tablename__ = "sessions"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    csrf: Mapped[str]
    expires: Mapped[int] = mapped_column(BigInteger)


class Replay(Base):
    __tablename__ = "replays"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    instrument_id: Mapped[str]
    dataset_version: Mapped[str | None] = mapped_column(String(36))
    input_manifest: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    calendar_profile: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    timeframe: Mapped[str]
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    cursor: Mapped[int] = mapped_column(BigInteger)
    # Warmup is compressed and deferred: stepping does not repeatedly load historical context.
    warmup_snapshot: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    warmup_count: Mapped[int] = mapped_column(default=0, server_default="0")
    bars: Mapped[list] = mapped_column(JSON)
    days: Mapped[list] = mapped_column(JSON)
    watches: Mapped[list] = mapped_column(JSON, default=list)
    signals: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


def make_engine(url, *, dedicated=False):
    if url.startswith("sqlite"):
        if settings.database_expected_version is not None:
            raise RuntimeError('PostgreSQL acceptance version gate cannot use SQLite')
        engine = create_engine(url, connect_args={"check_same_thread": False})
    else:
        jit, expected_version = settings.database_jit, settings.database_expected_version
        engine = create_engine(
            url,
            pool_size=1 if dedicated else settings.database_pool_size,
            max_overflow=0 if dedicated else settings.database_max_overflow,
            pool_timeout=settings.database_pool_timeout,
            pool_pre_ping=True,
            connect_args={"application_name": settings.database_application_name},
        )
        if jit != 'inherit' or expected_version is not None:

            @event.listens_for(engine, 'connect')
            def configure_postgresql(dbapi, _):
                # A session SET inside a transaction is undone by pool rollback.
                # Preserve libpq URL/PGOPTIONS settings and persist only our SET.
                autocommit = dbapi.autocommit
                dbapi.autocommit = True
                try:
                    with dbapi.cursor() as cursor:
                        if expected_version is not None:
                            cursor.execute('SHOW server_version_num')
                            actual_version = int(cursor.fetchone()[0])
                            if actual_version != expected_version:
                                raise RuntimeError('PostgreSQL version mismatch: '
                                                   f'expected {expected_version}, got {actual_version}')
                            cursor.execute('SHOW jit')
                            inherited_jit = cursor.fetchone()[0]
                            # pg_jit_available() returns false when jit=off.
                            # Probe with JIT enabled, then restore the final policy.
                            cursor.execute('SET SESSION jit=on')
                            cursor.execute('SELECT pg_jit_available()')
                            if not cursor.fetchone()[0]:
                                raise RuntimeError('PostgreSQL JIT provider unavailable')
                            cursor.execute(f'SET SESSION jit={inherited_jit}')
                        if jit != 'inherit':
                            cursor.execute(f'SET SESSION jit={jit}')
                finally:
                    dbapi.autocommit = autocommit
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def setup(dbapi, _):
            dbapi.execute("PRAGMA foreign_keys=ON")
            dbapi.execute("PRAGMA busy_timeout=5000")

    return engine


engine = make_engine(settings.database_url)
Session = sessionmaker(engine, expire_on_commit=False)


_local_session = ContextVar("isolated_session", default=None)


@contextmanager
def dedicated_connection():
    """Single extra connection for off-lock trading computation only."""
    pool = make_engine(settings.database_url, dedicated=True)
    token = _local_session.set(sessionmaker(pool, expire_on_commit=False))
    try:
        yield
    finally:
        _local_session.reset(token)
        pool.dispose()


@contextmanager
def transaction():
    with (_local_session.get() or Session).begin() as session:
        yield session


def bootstrap(db_engine=engine):
    from .trading import models as trading_models  # noqa: F401

    # Serialize first start across the API and both workers on PostgreSQL.
    with db_engine.begin() as connection:
        if db_engine.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(8675309)"))
        Base.metadata.create_all(connection)
        if db_engine.dialect.name == "sqlite":
            _bootstrap_history_modes(connection)
            _bootstrap_artifact_sharing(connection)
        with sessionmaker(bind=connection).begin() as db:
            from .trading.workflow_actions import MINIMUM_FORMAT_KEY
            # Upgrade pre-marker bk70 stores once, including existing controlled plans.
            # Never recreate a lost version floor on subsequent service restarts.
            migration = "oms.workflow_format_initialized"
            if not db.get(Preference, migration):
                if not db.get(Preference, MINIMUM_FORMAT_KEY):
                    # Format 8 is opt-in at approval. Bootstrapping alone must not require candle stops.
                    db.add(Preference(key=MINIMUM_FORMAT_KEY, value={"minimum": 7}))
                db.add(Preference(key=migration, value={"completed": True}))
            if not db.get(Preference, "auth.admin"):
                db.add(Preference(key="auth.admin", value={}))
            for name, label, calendar, precision in [
                ("EURUSD", "欧元 / 美元", "ny17", 5),
                ("XAUUSD", "黄金 / 美元", "ny17", 2),
                ("BTCUSD", "比特币 / 美元", "utc0", 2),
                ("BTCUSDT", "比特币 / USDT", "utc0", 2),
            ]:
                if not db.get(Instrument, name):
                    oanda = name in {"EURUSD", "XAUUSD"} and settings.fx_source == "oanda"
                    db.add(
                        Instrument(
                            id=name,
                            label=label,
                            symbol={"EURUSD": "EUR_USD", "XAUUSD": "XAU_USD"}[name]
                            if oanda
                            else name
                            if name == "BTCUSDT"
                            else name.lower(),
                            source="oanda"
                            if oanda
                            else "binance"
                            if name == "BTCUSDT"
                            else "dukascopy",
                            basis="last" if name == "BTCUSDT" else "bid",
                            enabled=False,
                            calendar=calendar,
                            precision=precision,
                        )
                    )
            from .realtime_switch import initialize_defaults

            initialize_defaults(db, now=now_ms())


def _bootstrap_artifact_sharing(connection):
    from sqlalchemy import inspect

    columns = {c["name"] for c in inspect(connection).get_columns("market_history_artifact_blocks")}
    for name, kind in (
        ("source_block_id", "VARCHAR(36) REFERENCES market_history_artifact_blocks(id)"),
        ("input_count", "BIGINT"), ("complete_count", "INTEGER"),
    ):
        if name not in columns:
            connection.execute(text(f"ALTER TABLE market_history_artifact_blocks ADD COLUMN {name} {kind}"))
    connection.execute(text("CREATE INDEX IF NOT EXISTS ix_market_history_artifact_blocks_source_block_id "
                            "ON market_history_artifact_blocks (source_block_id)"))


def _bootstrap_history_modes(connection):
    """Upgrade local SQLite stores; PostgreSQL uses the Alembic revision."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import Column, inspect

    operations = Operations(MigrationContext.configure(connection))
    for table in ("market_history_chunks", "market_history_read_attempts"):
        if "timeframe" not in {c["name"] for c in inspect(connection).get_columns(table)}:
            operations.add_column(table, Column("timeframe", String(4), nullable=False,
                                                 server_default="M1"))
    if "frame_plan" not in {c["name"] for c in inspect(connection).get_columns("market_dataset_maintenance")}:
        operations.add_column("market_dataset_maintenance",
                              Column("frame_plan", JSON(), nullable=False, server_default="{}"))
    constraints = inspect(connection).get_unique_constraints("market_history_chunks")
    old = next((c for c in constraints if c["column_names"] == ["version_id", "start"]), None)
    if old:
        with operations.batch_alter_table("market_history_chunks", naming_convention={
                "uq": "uq_%(table_name)s_%(column_0_name)s_%(column_1_name)s"}) as batch:
            batch.drop_constraint(old["name"] or "uq_market_history_chunks_version_id_start", type_="unique")
            batch.create_unique_constraint("uq_history_chunk_version_frame_start",
                                           ["version_id", "timeframe", "start"])


def candle_dict(c):
    return {
        "start": ms(c.start),
        "end": ms(c.end),
        "open": str(c.open),
        "high": str(c.high),
        "low": str(c.low),
        "close": str(c.close),
        "complete": c.complete,
        "revision": c.revision,
        "volume": format(c.volume, "f") if c.volume is not None else None,
        "volume_complete": bool(c.volume_complete),
    }


def candle_from(d):
    return Candle(
        instant(d["start"]),
        instant(d["end"]),
        *(Decimal(d[k]) for k in ["open", "high", "low", "close"]),
        d.get("complete", True),
        d.get("revision", 1),
        Decimal(d["volume"]) if d.get("volume") is not None else None,
        d.get("volume_complete", False),
        "volume" in d,
    )


def state_dict(state):
    return {
        "previous": candle_dict(state.previous) if state.previous else None,
        "last_event": ms(state.last_event) if state.last_event else None,
        "indicator_closes": list(state.indicator_closes),
        "indicator_reading": state.indicator_reading,
        **{
            key: getattr(state, key)
            for key in ["down_count", "up_count", "buy_ready", "sell_ready"]
        },
    }


def state_from(d):
    values = dict(d)
    values["previous"] = candle_from(d["previous"]) if d.get("previous") else None
    values["last_event"] = instant(d["last_event"]) if d.get("last_event") else None
    return State(**values)


def rule_from(d):
    try:
        return Rule(**{**d, "level": Decimal(d["level"]) if d.get("level") is not None else None})
    except InvalidOperation:
        raise ValueError("价格格式不正确")


class ChartWorkspace(Base):
    __tablename__ = "chart_workspaces"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(100))
    document: Mapped[dict] = mapped_column(JSON, default=dict)
    revision: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class ChartTemplate(Base):
    __tablename__ = "chart_indicator_templates"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(100))
    indicators: Mapped[list] = mapped_column(JSON, default=list)


class AdvancedWorkspace(Base):
    __tablename__ = "advanced_chart_workspaces"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(100))
    document: Mapped[dict] = mapped_column(JSON, default=dict)
    revision: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class MarketCoverage(Base):
    __tablename__ = "market_data_coverage"
    __table_args__ = (
        UniqueConstraint("instrument_id", "source", "basis", "start", "end"),
        Index("ix_market_coverage_interval", "instrument_id", "start", "end"),
    )
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"))
    source: Mapped[str] = mapped_column(String(32))
    basis: Mapped[str] = mapped_column(String(16))
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    observed: Mapped[int] = mapped_column(default=0)
    queried_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class MarketCoverageCheckpoint(Base):
    """Per actual identity proof migration, fenced by the Instrument row lock."""
    __tablename__ = "market_coverage_checkpoints"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    basis: Mapped[str] = mapped_column(String(16), primary_key=True)
    phase: Mapped[str] = mapped_column(String(20), default="structured", server_default="structured")
    structured_cursor: Mapped[str] = mapped_column(String(40), default="", server_default="")
    audit_cursor: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    complete: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    version: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class MarketCoverageProjection(Base):
    """Disjoint whole-minute proof intervals; raw proof/audit rows remain intact."""
    __tablename__ = "market_coverage_projection"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    basis: Mapped[str] = mapped_column(String(16), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    end: Mapped[int] = mapped_column(BigInteger)


class MarketCoverageQuarantine(Base):
    __tablename__ = "market_coverage_quarantine"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    basis: Mapped[str] = mapped_column(String(16), primary_key=True)
    record_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    reason: Mapped[str] = mapped_column(String(40))


class MarketCatalog(Base):
    __tablename__ = "market_instrument_catalog"
    __table_args__ = (
        Index("ix_market_instrument_catalog_source_symbol", "source", "symbol"),
        Index("ix_market_instrument_catalog_source_available", "source", "available"),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    symbol: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(200))
    asset_type: Mapped[str] = mapped_column(String(32))
    precision: Mapped[int]
    calendar: Mapped[str | None] = mapped_column(String(32))
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    available: Mapped[bool] = mapped_column(default=True)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")


class MarketDemand(Base):
    __tablename__ = "market_data_demand"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), index=True)
    composite_revision_id: Mapped[str | None] = mapped_column(
        ForeignKey("market_composite_revisions.id", name="fk_market_demand_composite_revision"), index=True)
    expires: Mapped[int] = mapped_column(BigInteger, index=True)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class WeeklyHistoryRequest(Base):
    __tablename__ = "weekly_history_requests"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), index=True)
    before: Mapped[int] = mapped_column(BigInteger)
    cursor: Mapped[int] = mapped_column(BigInteger)
    remaining: Mapped[int]
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    next_at: Mapped[int] = mapped_column(BigInteger, index=True)


class AdvancedPreference(Base):
    __tablename__ = "advanced_chart_preferences"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)
    name: Mapped[str] = mapped_column(String(250))
    tool: Mapped[str] = mapped_column(String(100), default="")
    content: Mapped[dict] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(default=1)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class ChartHistoryPlan(Base):
    """User-approved history start; target_end is a fixed initialization watermark."""
    __tablename__ = "chart_history_plans"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    target_start: Mapped[int] = mapped_column(BigInteger)
    target_end: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    cursor: Mapped[int | None] = mapped_column(BigInteger)
    realtime_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    realtime_end: Mapped[int] = mapped_column(BigInteger, default=0)


class ChartPublication(Base):
    """Atomically published continuous coverage, independently for each period."""
    __tablename__ = "chart_publications"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    complete_count: Mapped[int] = mapped_column(default=0)
    revision: Mapped[int] = mapped_column(default=1)
    initialized: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class ChartPublishedBar(Base):
    """Visible candle snapshot, separate from acquisition/aggregation staging."""
    __tablename__ = "chart_published_bars"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    end: Mapped[int] = mapped_column(BigInteger)
    complete: Mapped[bool] = mapped_column(Boolean)
    payload: Mapped[dict] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(default=1, server_default="1")


class ChartPublicationJob(Base):
    """Durable dirty buckets, committed with staging changes and cleared on publication."""
    __tablename__ = "chart_publication_jobs"
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    end: Mapped[int] = mapped_column(BigInteger)


PUBLICATION_SERVICE_SEQUENCE = Sequence('chart_publication_service_seq', metadata=Base.metadata)


class ChartPublicationState(Base):
    """Durable requests for one registered instrument/period, never display symbols."""
    __tablename__ = "chart_publication_state"
    __table_args__ = (Index("ix_publication_state_ready", "next_at", "last_service_seq"),)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    requested: Mapped[int] = mapped_column(BigInteger, default=1, server_default="1")
    processed: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    reasons: Mapped[int] = mapped_column(default=1, server_default="1")
    requested_at: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    served_at: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    last_service_seq: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    next_at: Mapped[int | None] = mapped_column(BigInteger, default=0)
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    blocked_reason: Mapped[str | None] = mapped_column(String(40))


class ProviderDataset(Base):
    """Native provider cache identity and proven ranges, never managed coverage."""
    __tablename__ = "provider_datasets"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    symbol: Mapped[str] = mapped_column(String(64))
    timeframe: Mapped[str] = mapped_column(String(8))
    metadata_json: Mapped[dict] = mapped_column(JSON)
    coverage: Mapped[list] = mapped_column(JSON, default=list)
    earliest: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(default=0)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=0)
    latest_at: Mapped[int] = mapped_column(BigInteger, default=0)
    accessed_at: Mapped[int] = mapped_column(BigInteger, default=now_ms, index=True)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    generation: Mapped[int] = mapped_column(default=0)


class ProviderBar(Base):
    __tablename__ = "provider_bars"
    __table_args__ = (Index("ix_provider_bars_range", "dataset_id", "chart_time"),)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("provider_datasets.id"), primary_key=True)
    start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chart_time: Mapped[int] = mapped_column(BigInteger)
    complete: Mapped[bool] = mapped_column(Boolean)
    payload: Mapped[dict] = mapped_column(JSON)
    observed_at: Mapped[int] = mapped_column(BigInteger)
    changed_at: Mapped[int] = mapped_column(BigInteger, default=0)
    price_confirmed_at: Mapped[int | None] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(default=1)


class NativeHistoryLoad(Base):
    """One owner's cancellable historical demand; pages remain dataset-shared."""
    __tablename__ = "native_history_loads"
    __table_args__ = (UniqueConstraint("owner", "request_id"),
                      Index("ix_native_history_loads_work", "state", "lease_until", "created_at"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    owner: Mapped[str] = mapped_column(String(64), index=True)
    request_id: Mapped[str] = mapped_column(String(100))
    query_json: Mapped[dict] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(16), default="waiting")
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    deadline: Mapped[int] = mapped_column(BigInteger)
    consumer_until: Mapped[int] = mapped_column(BigInteger)
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    generation: Mapped[int] = mapped_column(default=0)
    pages: Mapped[int] = mapped_column(default=0)
    stalls: Mapped[int] = mapped_column(default=0)
    error_json: Mapped[dict | None] = mapped_column(JSON)


class MarketStreamClient(Base):
    __tablename__ = "market_stream_clients"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_hash: Mapped[str] = mapped_column(String(64), index=True)
    client: Mapped[str] = mapped_column(String(64))
    expires: Mapped[int] = mapped_column(BigInteger, index=True)


class MarketStreamTask(Base):
    __tablename__ = "market_stream_tasks"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    identity: Mapped[dict] = mapped_column(JSON)
    query: Mapped[dict] = mapped_column(JSON)
    sequence: Mapped[int] = mapped_column(BigInteger, default=0)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    fingerprint: Mapped[str] = mapped_column(String(64), default="")
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    owner_token: Mapped[str | None] = mapped_column(String(36))
    owner_until: Mapped[int] = mapped_column(BigInteger, default=0)
    input_signal: Mapped[str] = mapped_column(String(64), default="")
    result_epoch: Mapped[str] = mapped_column(String(36), default=uid)
    next_at: Mapped[int] = mapped_column(BigInteger, default=0, index=True)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    expires: Mapped[int] = mapped_column(BigInteger, index=True)


class MarketStreamSubscription(Base):
    __tablename__ = "market_stream_subscriptions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("market_stream_clients.id"), index=True)
    listener: Mapped[str] = mapped_column(String(100))
    generation: Mapped[int] = mapped_column(BigInteger)
    task_id: Mapped[str | None] = mapped_column(ForeignKey("market_stream_tasks.id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    expires: Mapped[int] = mapped_column(BigInteger, index=True)


class MarketStreamResult(Base):
    __tablename__ = "market_stream_results"
    task_id: Mapped[str] = mapped_column(ForeignKey("market_stream_tasks.id"), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class ProviderInterest(Base):
    """Session-owned finite targets; dataset data/leases are shared globally."""
    __tablename__ = "provider_interests"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client: Mapped[str] = mapped_column(String(64), index=True)
    listener: Mapped[str] = mapped_column(String(100))
    dataset_id: Mapped[str] = mapped_column(ForeignKey("provider_datasets.id"), index=True)
    subscribed: Mapped[bool] = mapped_column(Boolean, default=False)
    expires: Mapped[int] = mapped_column(BigInteger, index=True)
    accessed_at: Mapped[int] = mapped_column(BigInteger)
    targets: Mapped[list] = mapped_column(JSON, default=list)
    indicators: Mapped[list] = mapped_column(JSON, default=list)
    cursor: Mapped[int] = mapped_column(BigInteger, default=0)
    revision: Mapped[int] = mapped_column(default=0)
    next_poll: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(String(200))


class ChartViewportDemand(Base):
    """Expiring interaction priority; expiry never deletes the durable plan."""
    __tablename__ = "chart_viewport_demands"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    instrument_id: Mapped[str] = mapped_column(ForeignKey("instruments.id"), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    warm_start: Mapped[int] = mapped_column(BigInteger)
    focused: Mapped[bool] = mapped_column(Boolean)
    expires: Mapped[int] = mapped_column(BigInteger, index=True)


AGGREGATION_SERVICE_SEQUENCE = Sequence('chart_aggregation_service_seq', metadata=Base.metadata)


class ChartAggregationState(Base):
    """Durable service order for an identity/period across all its queued slices."""
    __tablename__ = 'chart_aggregation_state'
    instrument_id: Mapped[str] = mapped_column(ForeignKey('instruments.id'), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(8), primary_key=True)
    last_service_seq: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')


class ChartAggregationJob(Base):
    __tablename__ = 'chart_aggregation_jobs'
    kind: Mapped[str] = mapped_column(String(8), default='price', server_default='price')
    __table_args__ = (UniqueConstraint('instrument_id', 'timeframe', 'start', 'end'),
                     Index('ix_aggregation_jobs_ready', 'next_at', 'instrument_id', 'timeframe'))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    instrument_id: Mapped[str] = mapped_column(String(40), ForeignKey('instruments.id'))
    timeframe: Mapped[str] = mapped_column(String(8))
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    attempts: Mapped[int] = mapped_column(default=0)
    next_at: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(String(200))


class VolumeBackfillJob(Base):
    __tablename__ = "volume_backfill_jobs"
    __table_args__ = (Index("ix_volume_jobs_selection", "status", "next_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    instrument_id: Mapped[str] = mapped_column(String(40), ForeignKey("instruments.id"), index=True)
    source: Mapped[str] = mapped_column(String(32))
    symbol: Mapped[str] = mapped_column(String(64))
    basis: Mapped[str] = mapped_column(String(16))
    calendar: Mapped[str] = mapped_column(String(16))
    calendar_profile: Mapped[dict] = mapped_column(JSON)
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    cursor: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    generation: Mapped[int] = mapped_column(default=0)
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_until: Mapped[int] = mapped_column(BigInteger, default=0)
    attempts: Mapped[int] = mapped_column(default=0)
    next_at: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(String(250))
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class VolumeBackfillSegment(Base):
    __tablename__ = "volume_backfill_segments"
    __table_args__ = (Index("ix_volume_segments_range", "job_id", "start", "end"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[str] = mapped_column(String(36), ForeignKey("volume_backfill_jobs.id"))
    start: Mapped[int] = mapped_column(BigInteger)
    end: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(24))
    detail: Mapped[str | None] = mapped_column(String(250))


class AgentCredential(Base):
    __tablename__ = "agent_credentials"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    agent_id: Mapped[str] = mapped_column(String(80), index=True)
    scopes: Mapped[list] = mapped_column(JSON)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    revoked_at: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    quota_start: Mapped[int] = mapped_column(BigInteger, default=0)
    quota_count: Mapped[int] = mapped_column(default=0)


class AgentOperation(Base):
    __tablename__ = "agent_operations"
    __table_args__ = (UniqueConstraint("agent_id", "capability", "key"),)
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=uid)
    agent_id: Mapped[str] = mapped_column(String(80))
    capability: Mapped[str] = mapped_column(String(80))
    key: Mapped[str] = mapped_column(String(100))
    intent_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class NoticeStream(Base):
    """Commit-order publication lock; IDs and source audit IDs are not cursors."""
    __tablename__ = "notice_streams"
    subject: Mapped[str] = mapped_column(String(80), primary_key=True)
    epoch: Mapped[str] = mapped_column(String(36), default=uid)
    seq: Mapped[int] = mapped_column(BigInteger, default=0)
    floor: Mapped[int] = mapped_column(BigInteger, default=0)
    started_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    cursor_secret: Mapped[str] = mapped_column(String(64), default=lambda: uuid.uuid4().hex)


class NoticeIncident(Base):
    __tablename__ = "notice_incidents"
    __table_args__ = (Index("ix_notice_incident_open", "subject", "dedupe_key", "closed_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    subject: Mapped[str] = mapped_column(String(80), index=True)
    dedupe_key: Mapped[str] = mapped_column(String(64))
    first_at: Mapped[int] = mapped_column(BigInteger)
    last_at: Mapped[int] = mapped_column(BigInteger)
    closed_at: Mapped[int | None] = mapped_column(BigInteger)
    count: Mapped[int] = mapped_column(default=0)
    severity: Mapped[int] = mapped_column(default=0)
    source_version: Mapped[int] = mapped_column(BigInteger, default=0)
    last_event_id: Mapped[str] = mapped_column(String(80), default="")


class NoticeEvent(Base):
    __tablename__ = "notice_events"
    __table_args__ = (
        Index("ix_notice_history", "subject", "occurred_at", "id"),
        Index("ix_notice_source", "subject", "source_kind", "source_id"),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    subject: Mapped[str] = mapped_column(String(80), index=True)
    source_domain: Mapped[str] = mapped_column(String(20), index=True)
    source_kind: Mapped[str] = mapped_column(String(40))
    source_id: Mapped[str] = mapped_column(String(100))
    incident_id: Mapped[str] = mapped_column(String(36), index=True)
    occurred_at: Mapped[int] = mapped_column(BigInteger)
    recorded_at: Mapped[int] = mapped_column(BigInteger)
    first_seq: Mapped[int] = mapped_column(BigInteger)
    version: Mapped[int] = mapped_column(BigInteger)
    severity: Mapped[str] = mapped_column(String(12), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    workspace: Mapped[str] = mapped_column(String(80), default="", index=True)
    instrument: Mapped[str] = mapped_column(String(120), default="", index=True)
    viewed_at: Mapped[int | None] = mapped_column(BigInteger)
    handled_at: Mapped[int | None] = mapped_column(BigInteger)
    attention: Mapped[bool] = mapped_column(Boolean, default=False)
    backfill: Mapped[bool] = mapped_column(Boolean, default=False)
    body: Mapped[dict] = mapped_column(JSON)
    intake_hash: Mapped[str | None] = mapped_column(String(64))


class NoticeChange(Base):
    __tablename__ = "notice_changes"
    subject: Mapped[str] = mapped_column(String(80), primary_key=True)
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(80), index=True)
    at: Mapped[int] = mapped_column(BigInteger, index=True)
    kind: Mapped[str] = mapped_column(String(20))
    body: Mapped[dict] = mapped_column(JSON)


class NoticeSourceReceipt(Base):
    """Never discard receipts while the corresponding reliable source can replay."""
    __tablename__ = "notice_source_receipts"
    source_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    event_id: Mapped[str | None] = mapped_column(String(80))
    at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class NoticeObservation(Base):
    __tablename__ = "notice_observations"
    __table_args__ = (Index("ix_notice_observation_timeline", "event_id", "at", "id"),)
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(80))
    subject: Mapped[str] = mapped_column(String(80))
    profile: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(24))
    reported_at: Mapped[int | None] = mapped_column(BigInteger)
    at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    intent_hash: Mapped[str] = mapped_column(String(64))


class NoticeIntake(Base):
    """Authenticated browser source, independent of projection availability."""
    __tablename__ = "notice_intakes"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    subject: Mapped[str] = mapped_column(String(80), index=True)
    profile: Mapped[str] = mapped_column(String(80))
    at: Mapped[int] = mapped_column(BigInteger, default=now_ms, index=True)
    intent_hash: Mapped[str] = mapped_column(String(64))
    body: Mapped[dict] = mapped_column(JSON)


class NoticeIntakeBudget(Base):
    __tablename__ = "notice_intake_budgets"
    subject: Mapped[str] = mapped_column(String(80), primary_key=True)
    at: Mapped[int] = mapped_column(BigInteger)
    tokens: Mapped[float]


class MarketSwitchRun(Base):
    """Durable switch record; only a persisted succeeded row unlocks cleanup."""
    __tablename__ = "market_switch_runs"
    __table_args__ = (
        Index("ix_market_switch_run_unlock", "state", "finished_at"),
        Index("ix_market_switch_run_dedupe", "kind", "composite_id", "scheduled_for"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    kind: Mapped[str] = mapped_column(String(32))
    composite_id: Mapped[str | None] = mapped_column(String(64))
    previous_revision_id: Mapped[str | None] = mapped_column(String(36))
    target_revision_id: Mapped[str | None] = mapped_column(String(36))
    state: Mapped[str] = mapped_column(String(16), default="preparing")
    attempts: Mapped[int] = mapped_column(default=0)
    phase: Mapped[str | None] = mapped_column(String(32))
    scheduled_for: Mapped[int] = mapped_column(BigInteger)
    started_at: Mapped[int | None] = mapped_column(BigInteger)
    finished_at: Mapped[int | None] = mapped_column(BigInteger)
    error_summary: Mapped[dict | None] = mapped_column(JSON)
    shadow_report: Mapped[dict | None] = mapped_column(JSON)
    activation: Mapped[dict | None] = mapped_column(JSON)
    retention: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


# Capture writes only to the existing reliable Audit table in the source transaction.
# It never accesses notification projections or calls external channels.
from . import notification_sources as _notification_sources  # noqa: E402,F401


class BriefingPlan(Base):
    """One daily plan in the existing single-user workspace."""
    __tablename__ = "briefing_plans"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    group_ids: Mapped[list] = mapped_column(JSON, default=list)
    revision: Mapped[int] = mapped_column(default=1)
    next_run_at: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class BriefingReport(Base):
    __tablename__ = "briefing_reports"
    __table_args__ = (UniqueConstraint("plan_id", "scheduled_for"), Index("ix_briefing_reports_history", "mode", "created_at", "id"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    plan_id: Mapped[str] = mapped_column(ForeignKey("briefing_plans.id"))
    mode: Mapped[str] = mapped_column(String(16))
    scheduled_for: Mapped[int | None] = mapped_column(BigInteger)
    cutoff_at: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempt: Mapped[int] = mapped_column(default=0)
    snapshot: Mapped[dict] = mapped_column(JSON)
    body: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    started_at: Mapped[int | None] = mapped_column(BigInteger)
    finished_at: Mapped[int | None] = mapped_column(BigInteger)
    notification_id: Mapped[str | None] = mapped_column(ForeignKey("notifications.id"))
    error: Mapped[str | None] = mapped_column(String(500))
