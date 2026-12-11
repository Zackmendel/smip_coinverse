"""Add pipeline_runs table for Phase 5.1 PostgreSQL-coordinated pipeline execution.

Revision ID: 0007_pipeline_automation
Revises: 0006_publication_destinations
Create Date: 2026-12-11 13:00:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0007_pipeline_automation"
down_revision: Union[str, Sequence[str], None] = "0006_publication_destinations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "pipeline_runs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("pipeline_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'running'"), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("jobs_attempted", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("jobs_succeeded", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("jobs_failed", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "detection_status",
            sa.Text(),
            server_default=sa.text("'skipped'"),
            nullable=False,
        ),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('running', 'success', 'partial', 'failed')",
            name=op.f("ck_pipeline_runs_status_valid"),
        ),
        sa.CheckConstraint(
            "detection_status IN ('skipped', 'success', 'failed')",
            name=op.f("ck_pipeline_runs_detection_status_valid"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_runs")),
    )
    op.create_index(
        "ix_pipeline_runs_name_started",
        "pipeline_runs",
        ["pipeline_name", sa.literal_column("started_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_pipeline_runs_status_started",
        "pipeline_runs",
        ["status", sa.literal_column("started_at DESC")],
        unique=False,
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'smip_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE pipeline_runs TO smip_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_status_started", table_name="pipeline_runs")
    op.drop_index("ix_pipeline_runs_name_started", table_name="pipeline_runs")
    op.drop_table("pipeline_runs")
