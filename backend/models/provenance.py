from datetime import datetime
from typing import Any
import uuid
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    Text,
    desc,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db.base import Base


class IngestionRun(Base):
    """Operational provenance log for every data ingestion job execution."""

    __tablename__ = "ingestion_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'success', 'partial', 'failed')",
            name="status_valid",
        ),
        Index("ix_ingestion_runs_job_started", "job_name", desc("started_at")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    job_name: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    records_written: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    raw_responses: Mapped[list["RawApiResponse"]] = relationship(back_populates="ingestion_run")


class RawApiResponse(Base):
    """Immutable audit log of raw external provider payloads for replay and provenance."""

    __tablename__ = "raw_api_responses"
    __table_args__ = (
        Index("ix_raw_api_responses_source_endpoint_fetched", "source", "endpoint", desc("fetched_at")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ingestion_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ingestion_runs.id", ondelete="SET NULL"), nullable=True
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    request_params: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    payload: Mapped[Any] = mapped_column(JSONB, nullable=False)
    http_status: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    ingestion_run: Mapped["IngestionRun | None"] = relationship(back_populates="raw_responses")


class PipelineRun(Base):
    """Operational execution log for coordinated ingestion + intelligence pipeline cycles."""

    __tablename__ = "pipeline_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'success', 'partial', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "detection_status IN ('skipped', 'success', 'failed')",
            name="detection_status_valid",
        ),
        Index("ix_pipeline_runs_name_started", "pipeline_name", desc("started_at")),
        Index("ix_pipeline_runs_status_started", "status", desc("started_at")),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    pipeline_name: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="running")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    jobs_attempted: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    jobs_succeeded: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    jobs_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    detection_status: Mapped[str] = mapped_column(Text, nullable=False, server_default="skipped")
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )


class ReportTriggerClaim(Base):
    """PostgreSQL-backed idempotency claim and attempt ledger for automated AI report triggers."""

    __tablename__ = "report_trigger_claims"
    __table_args__ = (
        CheckConstraint(
            "trigger_type IN ("
            "'scheduled_market', 'scheduled_asset', 'critical_event', "
            "'daily_brief', 'market_update_6h', 'weekly_review', "
            "'volume_anomalies', 'liquidity_watch', 'market_movers', "
            "'emerging_tokens', 'price_movement', 'onchain_activity', "
            "'token_research'"
            ")",
            name="trigger_type_valid",
        ),
        CheckConstraint(
            "scope_type IN ('ecosystem', 'market', 'asset', 'pool')",
            name="scope_type_valid",
        ),
        CheckConstraint(
            "status IN ('claimed', 'completed', 'failed')",
            name="status_valid",
        ),
        Index("ix_report_trigger_claims_last_attempt", desc("last_attempt_at")),
        Index(
            "ix_report_trigger_claims_type_scope_attempt",
            "trigger_type",
            "scope_identifier",
            desc("last_attempt_at"),
        ),
        Index("ix_report_trigger_claims_status_pipeline", "status", "pipeline_run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    trigger_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    trigger_type: Mapped[str] = mapped_column(Text, nullable=False)
    scope_type: Mapped[str] = mapped_column(Text, nullable=False)
    scope_identifier: Mapped[str] = mapped_column(Text, nullable=False)
    pipeline_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("pipeline_runs.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="claimed")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="2")
    report_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ai_reports.id", ondelete="SET NULL"), nullable=True
    )
    claimed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    next_retry_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
