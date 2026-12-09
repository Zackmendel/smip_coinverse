"""0003 intelligence and reporting: events, AI reports, immutable evidence, approvals, publications

Revision ID: 0003_intelligence_and_reporting
Revises: 0002_onchain_series_and_news
Create Date: 2026-12-09
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0003_intelligence_and_reporting"
down_revision: Union[str, Sequence[str], None] = "0002_onchain_series_and_news"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "intelligence_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), server_default=sa.text("'info'"), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("metrics_json", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("source", sa.Text(), server_default=sa.text("'smip_intelligence'"), nullable=False),
        sa.Column("dedupe_key", sa.Text(), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("severity IN ('info', 'warning', 'critical')", name="ck_intelligence_events_severity_valid"),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], name="fk_intelligence_events_asset_id_assets", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["pool_id"], ["pools.id"], name="fk_intelligence_events_pool_id_pools", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_intelligence_events"),
        sa.UniqueConstraint("dedupe_key", name="uq_intelligence_events_dedupe_key"),
    )
    op.create_index("ix_intelligence_events_detected_at", "intelligence_events", [sa.text("detected_at DESC")])
    op.create_index("ix_intelligence_events_asset_detected", "intelligence_events", ["asset_id", sa.text("detected_at DESC")])
    op.create_index("ix_intelligence_events_pool_detected", "intelligence_events", ["pool_id", sa.text("detected_at DESC")])

    op.create_table(
        "ai_reports",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("scope_type", sa.Text(), nullable=False),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text(), server_default=sa.text("'draft'"), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("report_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("scope_type IN ('market', 'asset', 'pool')", name="ck_ai_reports_scope_type_valid"),
        sa.CheckConstraint("status IN ('draft', 'in_review', 'approved', 'rejected', 'published')", name="ck_ai_reports_status_valid"),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], name="fk_ai_reports_asset_id_assets", ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["pool_id"], ["pools.id"], name="fk_ai_reports_pool_id_pools", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_ai_reports"),
    )
    op.create_index("ix_ai_reports_generated_at", "ai_reports", [sa.text("generated_at DESC")])
    op.create_index("ix_ai_reports_status_generated", "ai_reports", ["status", sa.text("generated_at DESC")])

    op.create_table(
        "report_evidence",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("report_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_type", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("record_id", sa.Text(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ingested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("evidence_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "evidence_type IN ("
            "'ingestion_run', 'raw_api_response', 'token_market_snapshot', "
            "'pool_snapshot', 'ohlcv_candle', 'pool_trade', 'token_holder_snapshot', "
            "'news_item', 'intelligence_event', 'external_reference'"
            ")",
            name="ck_report_evidence_evidence_type_valid",
        ),
        sa.CheckConstraint(
            "(evidence_type = 'external_reference') OR (record_id IS NOT NULL)",
            name="ck_report_evidence_internal_evidence_requires_record_id",
        ),
        sa.CheckConstraint(
            "(evidence_type <> 'external_reference') OR (source_url IS NOT NULL)",
            name="ck_report_evidence_external_reference_requires_source_url",
        ),
        sa.ForeignKeyConstraint(["report_id"], ["ai_reports.id"], name="fk_report_evidence_report_id_ai_reports", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["ingestion_runs.id"],
            name="fk_report_evidence_ingestion_run_id_ingestion_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_report_evidence"),
    )
    op.create_index("ix_report_evidence_report_type", "report_evidence", ["report_id", "evidence_type"])
    op.create_index("ix_report_evidence_type_record", "report_evidence", ["evidence_type", "record_id"])

    op.create_table(
        "report_approvals",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("report_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("reviewer", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("decision IN ('approved', 'changes_requested', 'rejected')", name="ck_report_approvals_decision_valid"),
        sa.ForeignKeyConstraint(["report_id"], ["ai_reports.id"], name="fk_report_approvals_report_id_ai_reports", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_report_approvals"),
    )
    op.create_index("ix_report_approvals_report_decided", "report_approvals", ["report_id", sa.text("decided_at DESC")])

    op.create_table(
        "report_publications",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("report_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("external_ref", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('pending', 'published', 'failed')", name="ck_report_publications_status_valid"),
        sa.ForeignKeyConstraint(["report_id"], ["ai_reports.id"], name="fk_report_publications_report_id_ai_reports", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name="pk_report_publications"),
    )
    op.create_index("ix_report_publications_report_channel", "report_publications", ["report_id", "channel"])


def downgrade() -> None:
    op.drop_index("ix_report_publications_report_channel", table_name="report_publications")
    op.drop_table("report_publications")

    op.drop_index("ix_report_approvals_report_decided", table_name="report_approvals")
    op.drop_table("report_approvals")

    op.drop_index("ix_report_evidence_type_record", table_name="report_evidence")
    op.drop_index("ix_report_evidence_report_type", table_name="report_evidence")
    op.drop_table("report_evidence")

    op.drop_index("ix_ai_reports_status_generated", table_name="ai_reports")
    op.drop_index("ix_ai_reports_generated_at", table_name="ai_reports")
    op.drop_table("ai_reports")

    op.drop_index("ix_intelligence_events_pool_detected", table_name="intelligence_events")
    op.drop_index("ix_intelligence_events_asset_detected", table_name="intelligence_events")
    op.drop_index("ix_intelligence_events_detected_at", table_name="intelligence_events")
    op.drop_table("intelligence_events")
