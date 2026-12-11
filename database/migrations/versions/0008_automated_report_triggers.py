"""Add automated report trigger_key and report_trigger_claims ledger for Phase 5.2.

Revision ID: 0008_automated_report_triggers
Revises: 0007_pipeline_automation
Create Date: 2026-12-11 13:35:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0008_automated_report_triggers"
down_revision: Union[str, Sequence[str], None] = "0007_pipeline_automation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Nullable unique trigger_key on ai_reports (NULL for manual CLI reports).
    op.add_column("ai_reports", sa.Column("trigger_key", sa.Text(), nullable=True))
    op.create_index(
        "uq_ai_reports_trigger_key",
        "ai_reports",
        ["trigger_key"],
        unique=True,
        postgresql_where=sa.text("trigger_key IS NOT NULL"),
    )

    # 2. PostgreSQL-backed claim/attempt ledger for concurrency-safe automated reporting.
    op.create_table(
        "report_trigger_claims",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("trigger_key", sa.Text(), nullable=False),
        sa.Column("trigger_type", sa.Text(), nullable=False),
        sa.Column("scope_type", sa.Text(), nullable=False),
        sa.Column("scope_identifier", sa.Text(), nullable=False),
        sa.Column("pipeline_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.Text(), server_default=sa.text("'claimed'"), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("2"), nullable=False),
        sa.Column("report_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "claimed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "last_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("next_retry_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_runs.id"],
            name=op.f("fk_report_trigger_claims_pipeline_run_id_pipeline_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["ai_reports.id"],
            name=op.f("fk_report_trigger_claims_report_id_ai_reports"),
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "trigger_type IN ('scheduled_market', 'scheduled_asset', 'critical_event')",
            name=op.f("ck_report_trigger_claims_trigger_type_valid"),
        ),
        sa.CheckConstraint(
            "scope_type IN ('market', 'asset', 'pool')",
            name=op.f("ck_report_trigger_claims_scope_type_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('claimed', 'completed', 'failed')",
            name=op.f("ck_report_trigger_claims_status_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_report_trigger_claims")),
        sa.UniqueConstraint("trigger_key", name=op.f("uq_report_trigger_claims_trigger_key")),
    )
    op.create_index(
        "ix_report_trigger_claims_last_attempt",
        "report_trigger_claims",
        [sa.literal_column("last_attempt_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_report_trigger_claims_type_scope_attempt",
        "report_trigger_claims",
        ["trigger_type", "scope_identifier", sa.literal_column("last_attempt_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_report_trigger_claims_status_pipeline",
        "report_trigger_claims",
        ["status", "pipeline_run_id"],
        unique=False,
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'smip_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE report_trigger_claims TO smip_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_index("ix_report_trigger_claims_status_pipeline", table_name="report_trigger_claims")
    op.drop_index("ix_report_trigger_claims_type_scope_attempt", table_name="report_trigger_claims")
    op.drop_index("ix_report_trigger_claims_last_attempt", table_name="report_trigger_claims")
    op.drop_table("report_trigger_claims")
    op.drop_index("uq_ai_reports_trigger_key", table_name="ai_reports")
    op.drop_column("ai_reports", "trigger_key")
