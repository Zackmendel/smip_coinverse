from datetime import datetime
from decimal import Decimal
from typing import Any
import uuid
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Numeric,
    Text,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db.base import Base


ALLOWED_EVIDENCE_TYPES: tuple[str, ...] = (
    "ingestion_run",
    "raw_api_response",
    "token_market_snapshot",
    "pool_snapshot",
    "ohlcv_candle",
    "pool_trade",
    "token_holder_snapshot",
    "news_item",
    "intelligence_event",
    "external_reference",
)


ALLOWED_SIGNIFICANCE_TIERS: tuple[str, ...] = (
    "detected_condition",
    "meaningful_event",
    "report_worthy",
)


class IntelligenceEvent(Base):
    """Deterministic market/liquidity/holder intelligence events."""

    __tablename__ = "intelligence_events"
    __table_args__ = (
        CheckConstraint(
            "severity IN ('info', 'warning', 'critical')",
            name="severity_valid",
        ),
        CheckConstraint(
            "significance_score IS NULL OR (significance_score >= 0 AND significance_score <= 100)",
            name="significance_score_range",
        ),
        CheckConstraint(
            "significance_tier IS NULL OR significance_tier IN ('detected_condition', 'meaningful_event', 'report_worthy')",
            name="significance_tier_valid",
        ),
        CheckConstraint(
            "observation_window_start IS NULL OR observation_window_end IS NULL OR observation_window_end >= observation_window_start",
            name="observation_window_valid",
        ),
        Index("ix_intelligence_events_detected_at", desc("detected_at")),
        Index("ix_intelligence_events_asset_detected", "asset_id", desc("detected_at")),
        Index("ix_intelligence_events_pool_detected", "pool_id", desc("detected_at")),
        Index("ix_intelligence_events_group_detected", "event_group_key", desc("detected_at")),
        Index("ix_intelligence_events_significance_detected", "significance_tier", desc("detected_at")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    pool_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pools.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False, server_default="info")
    title: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    source: Mapped[str] = mapped_column(Text, nullable=False, server_default="smip_intelligence")
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    significance_score: Mapped[Decimal | None] = mapped_column(Numeric(), nullable=True)
    significance_tier: Mapped[str | None] = mapped_column(Text, nullable=True)
    rule_version: Mapped[str] = mapped_column(Text, nullable=False, server_default="v1")
    observation_window_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    observation_window_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    event_group_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence_meta: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AiReport(Base):
    """Structured AI-generated research reports backed by immutable evidence records."""

    __tablename__ = "ai_reports"
    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('market', 'asset', 'pool')",
            name="scope_type_valid",
        ),
        CheckConstraint(
            "status IN ('draft', 'in_review', 'approved', 'rejected', 'published')",
            name="status_valid",
        ),
        Index("ix_ai_reports_generated_at", desc("generated_at")),
        Index("ix_ai_reports_status_generated", "status", desc("generated_at")),
        Index(
            "uq_ai_reports_trigger_key",
            "trigger_key",
            unique=True,
            postgresql_where=text("trigger_key IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    scope_type: Mapped[str] = mapped_column(Text, nullable=False)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    pool_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pools.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="draft")
    title: Mapped[str] = mapped_column(Text, nullable=False)
    report_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    model_name: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    trigger_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    evidence_items: Mapped[list["ReportEvidence"]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )
    approvals: Mapped[list["ReportApproval"]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )
    publications: Mapped[list["ReportPublication"]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )


class ReportEvidence(Base):
    """Immutable evidence snapshot proving the exact data backing an AI report.

    Preserves both provenance identifiers (evidence_type, source, record_id,
    observed_at, ingested_at, ingestion_run_id, source_url) AND a structured
    immutable evidence_snapshot JSONB payload so historical reports remain
    verifiable even if upstream market records are later updated or archived.
    """

    __tablename__ = "report_evidence"
    __table_args__ = (
        CheckConstraint(
            "evidence_type IN ("
            "'ingestion_run', 'raw_api_response', 'token_market_snapshot', "
            "'pool_snapshot', 'ohlcv_candle', 'pool_trade', 'token_holder_snapshot', "
            "'news_item', 'intelligence_event', 'external_reference'"
            ")",
            name="evidence_type_valid",
        ),
        CheckConstraint(
            "(evidence_type = 'external_reference') OR (record_id IS NOT NULL)",
            name="internal_evidence_requires_record_id",
        ),
        CheckConstraint(
            "(evidence_type <> 'external_reference') OR (source_url IS NOT NULL)",
            name="external_reference_requires_source_url",
        ),
        Index("ix_report_evidence_report_type", "report_id", "evidence_type"),
        Index("ix_report_evidence_type_record", "evidence_type", "record_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_reports.id", ondelete="CASCADE"), nullable=False
    )
    evidence_type: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    record_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ingested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ingestion_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion_runs.id", ondelete="SET NULL"), nullable=True
    )
    evidence_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    report: Mapped["AiReport"] = relationship(back_populates="evidence_items")


class ReportApproval(Base):
    """Audit trail of human/workflow review decisions on AI reports."""

    __tablename__ = "report_approvals"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('approved', 'changes_requested', 'rejected')",
            name="decision_valid",
        ),
        Index("ix_report_approvals_report_decided", "report_id", desc("decided_at")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_reports.id", ondelete="CASCADE"), nullable=False
    )
    reviewer: Mapped[str] = mapped_column(Text, nullable=False)
    decision: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    report: Mapped["AiReport"] = relationship(back_populates="approvals")


class ReportPublication(Base):
    """Delivery tracking for publishing approved AI reports to external/internal channels."""

    __tablename__ = "report_publications"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'published', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "channel <> 'telegram' OR destination IN ('channel', 'private_chat')",
            name="destination_valid",
        ),
        Index("ix_report_publications_report_channel", "report_id", "channel"),
        Index(
            "ix_report_publications_report_channel_dest",
            "report_id",
            "channel",
            "destination",
        ),
        Index(
            "uq_report_publications_active_target",
            "report_id",
            "channel",
            "destination",
            unique=True,
            postgresql_where=text("status IN ('pending', 'published')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    report_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_reports.id", ondelete="CASCADE"), nullable=False
    )
    channel: Mapped[str] = mapped_column(Text, nullable=False)
    destination: Mapped[str] = mapped_column(Text, nullable=False, server_default="channel")
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="pending")
    external_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    report: Mapped["AiReport"] = relationship(back_populates="publications")
