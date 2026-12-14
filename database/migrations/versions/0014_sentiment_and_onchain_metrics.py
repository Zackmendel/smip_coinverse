"""Add market_sentiment_snapshots and onchain_activity_snapshots tables for V2.5.

Revision ID: 0014_sentiment_and_onchain
Revises: 0013_admin_wallet_auth
Create Date: 2026-12-14 07:10:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0014_sentiment_and_onchain"
down_revision: Union[str, Sequence[str], None] = "0013_admin_wallet_auth"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

V2_3_EVIDENCE_TYPES_SQL = (
    "'ingestion_run', 'raw_api_response', 'token_market_snapshot', "
    "'pool_snapshot', 'ohlcv_candle', 'pool_trade', 'token_holder_snapshot', "
    "'news_item', 'intelligence_event', 'ai_report', 'external_reference'"
)

V2_5_EVIDENCE_TYPES_SQL = (
    f"{V2_3_EVIDENCE_TYPES_SQL}, "
    "'market_sentiment_snapshot', 'onchain_activity_snapshot'"
)


def upgrade() -> None:
    op.create_table(
        "market_sentiment_snapshots",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "methodology_version",
            sa.Text(),
            server_default="smip-sentiment-v1.0",
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("composite_score", sa.Numeric(), nullable=True),
        sa.Column("classification", sa.Text(), nullable=True),
        sa.Column("pillar_completeness", sa.Numeric(), nullable=False),
        sa.Column("confidence", sa.Text(), nullable=False),
        sa.Column(
            "contributing_indicators",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "coverage_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "limitations",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "window_end >= window_start",
            name=op.f("ck_market_sentiment_snapshots_window_valid"),
        ),
        sa.CheckConstraint(
            "length(btrim(methodology_version)) > 0",
            name=op.f("ck_market_sentiment_snapshots_methodology_non_empty"),
        ),
        sa.CheckConstraint(
            "status IN ('computed', 'insufficient_data')",
            name=op.f("ck_market_sentiment_snapshots_status_valid"),
        ),
        sa.CheckConstraint(
            "classification IS NULL OR classification IN ("
            "'bearish', 'moderately_bearish', 'neutral', 'moderately_bullish', 'bullish'"
            ")",
            name=op.f("ck_market_sentiment_snapshots_classification_valid"),
        ),
        sa.CheckConstraint(
            "confidence IN ('low', 'medium', 'high')",
            name=op.f("ck_market_sentiment_snapshots_confidence_valid"),
        ),
        sa.CheckConstraint(
            "pillar_completeness >= 0 AND pillar_completeness <= 1",
            name=op.f("ck_market_sentiment_snapshots_completeness_range"),
        ),
        sa.CheckConstraint(
            "composite_score IS NULL OR (composite_score >= 0 AND composite_score <= 100)",
            name=op.f("ck_market_sentiment_snapshots_score_range"),
        ),
        sa.CheckConstraint(
            "(status = 'computed' AND composite_score IS NOT NULL AND classification IS NOT NULL) "
            "OR (status = 'insufficient_data' AND composite_score IS NULL AND classification IS NULL AND confidence = 'low')",
            name=op.f("ck_market_sentiment_snapshots_status_score_consistency"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_market_sentiment_snapshots")),
        sa.UniqueConstraint(
            "methodology_version",
            "window_start",
            "window_end",
            name="market_sentiment_snapshots_idempotency",
        ),
    )
    op.create_index(
        "ix_market_sentiment_snapshots_method_computed",
        "market_sentiment_snapshots",
        ["methodology_version", sa.literal_column("computed_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_market_sentiment_snapshots_computed_at",
        "market_sentiment_snapshots",
        [sa.literal_column("computed_at DESC")],
        unique=False,
    )

    op.create_table(
        "onchain_activity_snapshots",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("activity_scope", sa.Text(), nullable=False),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column(
            "is_exhaustive",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "is_stale",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "metrics_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "coverage_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "limitations",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "window_end >= window_start",
            name=op.f("ck_onchain_activity_snapshots_window_valid"),
        ),
        sa.CheckConstraint(
            "activity_scope IN ('dex_aggregate', 'network')",
            name=op.f("ck_onchain_activity_snapshots_scope_valid"),
        ),
        sa.CheckConstraint(
            "length(btrim(source_provider)) > 0",
            name=op.f("ck_onchain_activity_snapshots_source_non_empty"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_onchain_activity_snapshots")),
        sa.UniqueConstraint(
            "activity_scope",
            "source_provider",
            "window_start",
            "window_end",
            name="onchain_activity_snapshots_idempotency",
        ),
    )
    op.create_index(
        "ix_onchain_activity_snapshots_scope_computed",
        "onchain_activity_snapshots",
        ["activity_scope", sa.literal_column("computed_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_onchain_activity_snapshots_computed_at",
        "onchain_activity_snapshots",
        [sa.literal_column("computed_at DESC")],
        unique=False,
    )

    # Widen report_evidence.evidence_type CHECK constraint for V2.5 snapshot evidence types.
    # Leaves existing rows, append-only triggers, and smip_app grants on report_evidence untouched.
    op.execute(
        """
        ALTER TABLE report_evidence
            DROP CONSTRAINT IF EXISTS ck_report_evidence_ck_report_evidence_evidence_type_valid,
            DROP CONSTRAINT IF EXISTS ck_report_evidence_evidence_type_valid;
        """
    )
    op.create_check_constraint(
        op.f("ck_report_evidence_evidence_type_valid"),
        "report_evidence",
        f"evidence_type IN ({V2_5_EVIDENCE_TYPES_SQL})",
    )

    # Enforce defense-in-depth append-only immutability on historical snapshot tables
    # (matching 0004_append_only_audit_records):
    # 1. BEFORE UPDATE OR DELETE row-level triggers reusing prevent_append_only_mutation().
    # 2. Explicit REVOKE of UPDATE/DELETE/TRUNCATE from smip_app (even if default privileges
    #    granted them at table creation), granting only SELECT, INSERT, and sequence usage.
    op.execute(
        """
        CREATE TRIGGER trg_market_sentiment_snapshots_append_only
        BEFORE UPDATE OR DELETE ON market_sentiment_snapshots
        FOR EACH ROW
        EXECUTE FUNCTION prevent_append_only_mutation();
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_onchain_activity_snapshots_append_only
        BEFORE UPDATE OR DELETE ON onchain_activity_snapshots
        FOR EACH ROW
        EXECUTE FUNCTION prevent_append_only_mutation();
        """
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'smip_app') THEN
                REVOKE UPDATE, DELETE, TRUNCATE
                    ON TABLE market_sentiment_snapshots, onchain_activity_snapshots
                    FROM smip_app;
                GRANT SELECT, INSERT
                    ON TABLE market_sentiment_snapshots, onchain_activity_snapshots
                    TO smip_app;
                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO smip_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE report_evidence
            DROP CONSTRAINT IF EXISTS ck_report_evidence_ck_report_evidence_evidence_type_valid,
            DROP CONSTRAINT IF EXISTS ck_report_evidence_evidence_type_valid;
        """
    )
    op.create_check_constraint(
        op.f("ck_report_evidence_evidence_type_valid"),
        "report_evidence",
        f"evidence_type IN ({V2_3_EVIDENCE_TYPES_SQL})",
    )

    op.execute(
        "DROP TRIGGER IF EXISTS trg_onchain_activity_snapshots_append_only ON onchain_activity_snapshots;"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_market_sentiment_snapshots_append_only ON market_sentiment_snapshots;"
    )

    op.drop_index(
        "ix_onchain_activity_snapshots_computed_at",
        table_name="onchain_activity_snapshots",
    )
    op.drop_index(
        "ix_onchain_activity_snapshots_scope_computed",
        table_name="onchain_activity_snapshots",
    )
    op.drop_table("onchain_activity_snapshots")

    op.drop_index(
        "ix_market_sentiment_snapshots_computed_at",
        table_name="market_sentiment_snapshots",
    )
    op.drop_index(
        "ix_market_sentiment_snapshots_method_computed",
        table_name="market_sentiment_snapshots",
    )
    op.drop_table("market_sentiment_snapshots")
