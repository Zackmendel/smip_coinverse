"""Add hierarchical report taxonomy, public publication lifecycle, and typed-FK report_relations for V2.3.

Revision ID: 0012_hierarchical_reporting
Revises: 0011_expanded_intelligence
Create Date: 2026-12-12 19:20:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# Note: Alembic's alembic_version.version_num is VARCHAR(32);
# '0012_hierarchical_reporting' (27 chars) fits within the 32-char limit.
revision: str = "0012_hierarchical_reporting"
down_revision: Union[str, Sequence[str], None] = "0011_expanded_intelligence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

V2_REPORT_TYPES_SQL = (
    "'daily_brief', 'market_update_6h', 'weekly_review', "
    "'volume_anomalies', 'liquidity_watch', 'market_movers', "
    "'emerging_tokens', 'price_movement', 'onchain_activity', "
    "'token_research', 'legacy_v1'"
)

V2_TRIGGER_TYPES_SQL = (
    "'scheduled_market', 'scheduled_asset', 'critical_event', "
    "'daily_brief', 'market_update_6h', 'weekly_review', "
    "'volume_anomalies', 'liquidity_watch', 'market_movers', "
    "'emerging_tokens', 'price_movement', 'onchain_activity', "
    "'token_research'"
)


def upgrade() -> None:
    # 1. Extend ai_reports with V2 taxonomy, visibility, public publication lifecycle,
    #    permanent slug, version, reporting window, and validation audit metadata.
    #    Server defaults backfill existing V1 rows to legacy_v1 / internal / unpublished /
    #    legacy_unverified so historical rows can never become publicly visible via defaults.
    op.add_column(
        "ai_reports",
        sa.Column("report_type", sa.Text(), server_default=sa.text("'legacy_v1'"), nullable=False),
    )
    op.add_column(
        "ai_reports",
        sa.Column("visibility", sa.Text(), server_default=sa.text("'internal'"), nullable=False),
    )
    op.add_column(
        "ai_reports",
        sa.Column(
            "publication_status",
            sa.Text(),
            server_default=sa.text("'unpublished'"),
            nullable=False,
        ),
    )
    op.add_column(
        "ai_reports",
        sa.Column(
            "validation_status",
            sa.Text(),
            server_default=sa.text("'legacy_unverified'"),
            nullable=False,
        ),
    )
    op.add_column("ai_reports", sa.Column("slug", sa.Text(), nullable=True))
    op.add_column(
        "ai_reports",
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
    )
    op.add_column(
        "ai_reports",
        sa.Column("coverage_start_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "ai_reports",
        sa.Column("coverage_end_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "ai_reports",
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "ai_reports",
        sa.Column(
            "validation_errors_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )

    # Widen scope_type on ai_reports to include 'ecosystem'.
    # Drop both the 0003 naming-convention variant and canonical name so downgrade->upgrade is idempotent.
    op.execute(
        """
        ALTER TABLE ai_reports
            DROP CONSTRAINT IF EXISTS ck_ai_reports_ck_ai_reports_scope_type_valid,
            DROP CONSTRAINT IF EXISTS ck_ai_reports_scope_type_valid;
        """
    )
    op.create_check_constraint(
        op.f("ck_ai_reports_scope_type_valid"),
        "ai_reports",
        "scope_type IN ('ecosystem', 'market', 'asset', 'pool')",
    )

    # Check constraints on new ai_reports columns + database-level public publication guard.
    op.create_check_constraint(
        op.f("ck_ai_reports_report_type_valid"),
        "ai_reports",
        f"report_type IN ({V2_REPORT_TYPES_SQL})",
    )
    op.create_check_constraint(
        op.f("ck_ai_reports_visibility_valid"),
        "ai_reports",
        "visibility IN ('public', 'internal', 'private')",
    )
    op.create_check_constraint(
        op.f("ck_ai_reports_publication_status_valid"),
        "ai_reports",
        "publication_status IN ('unpublished', 'published', 'withheld')",
    )
    op.create_check_constraint(
        op.f("ck_ai_reports_validation_status_valid"),
        "ai_reports",
        "validation_status IN ('pending', 'passed', 'failed', 'legacy_unverified')",
    )
    op.create_check_constraint(
        op.f("ck_ai_reports_version_positive"),
        "ai_reports",
        "version >= 1",
    )
    op.create_check_constraint(
        op.f("ck_ai_reports_coverage_window_valid"),
        "ai_reports",
        "coverage_start_at IS NULL OR coverage_end_at IS NULL OR coverage_end_at >= coverage_start_at",
    )
    op.create_check_constraint(
        op.f("ck_ai_reports_public_publication_guard"),
        "ai_reports",
        (
            "publication_status <> 'published' OR ("
            "visibility = 'public' AND validation_status = 'passed' "
            "AND slug IS NOT NULL AND published_at IS NOT NULL"
            ")"
        ),
    )

    op.create_index(
        "uq_ai_reports_slug",
        "ai_reports",
        ["slug"],
        unique=True,
        postgresql_where=sa.text("slug IS NOT NULL"),
    )
    op.create_index(
        "ix_ai_reports_public_published",
        "ai_reports",
        ["visibility", "publication_status", sa.literal_column("published_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_ai_reports_type_published",
        "ai_reports",
        ["report_type", sa.literal_column("published_at DESC")],
        unique=False,
    )

    # 2. Allow 'ai_report' as an immutable evidence_type in report_evidence so primary
    #    reports (Daily Brief, Weekly Review) can cite persisted secondary reports.
    #    Leaves append-only triggers and smip_app grants on report_evidence untouched.
    # Drop both the 0003 naming-convention variant and canonical name so downgrade->upgrade is idempotent.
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
        (
            "evidence_type IN ("
            "'ingestion_run', 'raw_api_response', 'token_market_snapshot', "
            "'pool_snapshot', 'ohlcv_candle', 'pool_trade', 'token_holder_snapshot', "
            "'news_item', 'intelligence_event', 'ai_report', 'external_reference'"
            ")"
        ),
    )

    # 3. Widen report_trigger_claims CHECK constraints for V2 taxonomy and 'ecosystem' scope.
    op.drop_constraint(
        op.f("ck_report_trigger_claims_trigger_type_valid"),
        "report_trigger_claims",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_report_trigger_claims_trigger_type_valid"),
        "report_trigger_claims",
        f"trigger_type IN ({V2_TRIGGER_TYPES_SQL})",
    )
    op.drop_constraint(
        op.f("ck_report_trigger_claims_scope_type_valid"),
        "report_trigger_claims",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_report_trigger_claims_scope_type_valid"),
        "report_trigger_claims",
        "scope_type IN ('ecosystem', 'market', 'asset', 'pool')",
    )

    # 4. Create typed-FK report_relations table with strict referential integrity.
    op.create_table(
        "report_relations",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("report_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("relation_type", sa.Text(), nullable=False),
        sa.Column("related_report_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("intelligence_event_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("news_item_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["ai_reports.id"],
            name=op.f("fk_report_relations_report_id_ai_reports"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["related_report_id"],
            ["ai_reports.id"],
            name=op.f("fk_report_relations_related_report_id_ai_reports"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["intelligence_event_id"],
            ["intelligence_events.id"],
            name=op.f("fk_report_relations_intelligence_event_id_intelligence_events"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_report_relations_asset_id_assets"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"],
            ["pools.id"],
            name=op.f("fk_report_relations_pool_id_pools"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["news_item_id"],
            ["news_items.id"],
            name=op.f("fk_report_relations_news_item_id_news_items"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            (
                "relation_type IN ("
                "'synthesises_report', 'references_event', 'covers_asset', "
                "'covers_pool', 'references_news'"
                ")"
            ),
            name=op.f("ck_report_relations_relation_type_valid"),
        ),
        sa.CheckConstraint(
            (
                "((related_report_id IS NOT NULL)::int "
                "+ (intelligence_event_id IS NOT NULL)::int "
                "+ (asset_id IS NOT NULL)::int "
                "+ (pool_id IS NOT NULL)::int "
                "+ (news_item_id IS NOT NULL)::int) = 1"
            ),
            name=op.f("ck_report_relations_exact_one_target"),
        ),
        sa.CheckConstraint(
            (
                "(relation_type = 'synthesises_report' AND related_report_id IS NOT NULL) OR "
                "(relation_type = 'references_event' AND intelligence_event_id IS NOT NULL) OR "
                "(relation_type = 'covers_asset' AND asset_id IS NOT NULL) OR "
                "(relation_type = 'covers_pool' AND pool_id IS NOT NULL) OR "
                "(relation_type = 'references_news' AND news_item_id IS NOT NULL)"
            ),
            name=op.f("ck_report_relations_type_matches_target"),
        ),
        sa.CheckConstraint(
            "related_report_id IS NULL OR related_report_id <> report_id",
            name=op.f("ck_report_relations_no_self_reference"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_report_relations")),
    )

    op.create_index(
        "uq_report_relations_report",
        "report_relations",
        ["report_id", "relation_type", "related_report_id"],
        unique=True,
        postgresql_where=sa.text("related_report_id IS NOT NULL"),
    )
    op.create_index(
        "uq_report_relations_event",
        "report_relations",
        ["report_id", "relation_type", "intelligence_event_id"],
        unique=True,
        postgresql_where=sa.text("intelligence_event_id IS NOT NULL"),
    )
    op.create_index(
        "uq_report_relations_asset",
        "report_relations",
        ["report_id", "relation_type", "asset_id"],
        unique=True,
        postgresql_where=sa.text("asset_id IS NOT NULL"),
    )
    op.create_index(
        "uq_report_relations_pool",
        "report_relations",
        ["report_id", "relation_type", "pool_id"],
        unique=True,
        postgresql_where=sa.text("pool_id IS NOT NULL"),
    )
    op.create_index(
        "uq_report_relations_news",
        "report_relations",
        ["report_id", "relation_type", "news_item_id"],
        unique=True,
        postgresql_where=sa.text("news_item_id IS NOT NULL"),
    )
    op.create_index(
        "ix_report_relations_report_type",
        "report_relations",
        ["report_id", "relation_type"],
        unique=False,
    )
    op.create_index(
        "ix_report_relations_related_report",
        "report_relations",
        ["related_report_id"],
        unique=False,
        postgresql_where=sa.text("related_report_id IS NOT NULL"),
    )
    op.create_index(
        "ix_report_relations_asset",
        "report_relations",
        ["asset_id"],
        unique=False,
        postgresql_where=sa.text("asset_id IS NOT NULL"),
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'smip_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE report_relations TO smip_app;
                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO smip_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_index("ix_report_relations_asset", table_name="report_relations")
    op.drop_index("ix_report_relations_related_report", table_name="report_relations")
    op.drop_index("ix_report_relations_report_type", table_name="report_relations")
    op.drop_index("uq_report_relations_news", table_name="report_relations")
    op.drop_index("uq_report_relations_pool", table_name="report_relations")
    op.drop_index("uq_report_relations_asset", table_name="report_relations")
    op.drop_index("uq_report_relations_event", table_name="report_relations")
    op.drop_index("uq_report_relations_report", table_name="report_relations")
    op.drop_table("report_relations")

    op.drop_constraint(
        op.f("ck_report_trigger_claims_scope_type_valid"),
        "report_trigger_claims",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_report_trigger_claims_scope_type_valid"),
        "report_trigger_claims",
        "scope_type IN ('market', 'asset', 'pool')",
    )
    op.drop_constraint(
        op.f("ck_report_trigger_claims_trigger_type_valid"),
        "report_trigger_claims",
        type_="check",
    )
    op.create_check_constraint(
        op.f("ck_report_trigger_claims_trigger_type_valid"),
        "report_trigger_claims",
        "trigger_type IN ('scheduled_market', 'scheduled_asset', 'critical_event')",
    )

    op.drop_constraint(op.f("ck_report_evidence_evidence_type_valid"), "report_evidence", type_="check")
    op.create_check_constraint(
        op.f("ck_report_evidence_evidence_type_valid"),
        "report_evidence",
        (
            "evidence_type IN ("
            "'ingestion_run', 'raw_api_response', 'token_market_snapshot', "
            "'pool_snapshot', 'ohlcv_candle', 'pool_trade', 'token_holder_snapshot', "
            "'news_item', 'intelligence_event', 'external_reference'"
            ")"
        ),
    )

    op.drop_index("ix_ai_reports_type_published", table_name="ai_reports")
    op.drop_index("ix_ai_reports_public_published", table_name="ai_reports")
    op.drop_index("uq_ai_reports_slug", table_name="ai_reports")

    op.drop_constraint(op.f("ck_ai_reports_public_publication_guard"), "ai_reports", type_="check")
    op.drop_constraint(op.f("ck_ai_reports_coverage_window_valid"), "ai_reports", type_="check")
    op.drop_constraint(op.f("ck_ai_reports_version_positive"), "ai_reports", type_="check")
    op.drop_constraint(op.f("ck_ai_reports_validation_status_valid"), "ai_reports", type_="check")
    op.drop_constraint(op.f("ck_ai_reports_publication_status_valid"), "ai_reports", type_="check")
    op.drop_constraint(op.f("ck_ai_reports_visibility_valid"), "ai_reports", type_="check")
    op.drop_constraint(op.f("ck_ai_reports_report_type_valid"), "ai_reports", type_="check")

    op.drop_constraint(op.f("ck_ai_reports_scope_type_valid"), "ai_reports", type_="check")
    op.create_check_constraint(
        op.f("ck_ai_reports_scope_type_valid"),
        "ai_reports",
        "scope_type IN ('market', 'asset', 'pool')",
    )

    op.drop_column("ai_reports", "validation_errors_json")
    op.drop_column("ai_reports", "published_at")
    op.drop_column("ai_reports", "coverage_end_at")
    op.drop_column("ai_reports", "coverage_start_at")
    op.drop_column("ai_reports", "version")
    op.drop_column("ai_reports", "slug")
    op.drop_column("ai_reports", "validation_status")
    op.drop_column("ai_reports", "publication_status")
    op.drop_column("ai_reports", "visibility")
    op.drop_column("ai_reports", "report_type")
