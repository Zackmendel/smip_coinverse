"""Add V2.6 user allowlist, multi-user session binding, private report ownership, and subscriber workspace schema.

Revision ID: 0015_subscriber_workspace
Revises: 0014_sentiment_and_onchain
Create Date: 2026-12-14 10:20:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0015_subscriber_workspace"
down_revision: Union[str, Sequence[str], None] = "0014_sentiment_and_onchain"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Administrator-managed user registry (sole authoritative source of user role & active status).
    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("wallet_address", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("display_label", sa.Text(), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('admin', 'subscriber')",
            name=op.f("ck_users_role_valid"),
        ),
        sa.CheckConstraint(
            "length(btrim(wallet_address)) > 0",
            name=op.f("ck_users_wallet_non_empty"),
        ),
        sa.CheckConstraint(
            "is_active = true OR deactivated_at IS NOT NULL",
            name=op.f("ck_users_deactivated_requires_timestamp"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("wallet_address", name=op.f("uq_users_wallet_address")),
    )
    op.create_index("ix_users_role_active", "users", ["role", "is_active"], unique=False)

    # 2. Revoke all legacy pre-0015 sessions so active sessions always bind cleanly to users.id.
    op.execute(
        "UPDATE admin_auth_sessions SET revoked_at = COALESCE(revoked_at, NOW());"
    )
    op.add_column(
        "admin_auth_sessions",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_admin_auth_sessions_user_id_users"),
        "admin_auth_sessions",
        "users",
        ["user_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        op.f("ck_admin_auth_sessions_active_requires_user"),
        "admin_auth_sessions",
        "revoked_at IS NOT NULL OR user_id IS NOT NULL",
    )
    op.create_index(
        "ix_admin_auth_sessions_user_expires",
        "admin_auth_sessions",
        ["user_id", sa.literal_column("expires_at DESC")],
        unique=False,
    )

    # 3. Extend ai_reports with private report ownership (ON DELETE RESTRICT + composite unique for tenant FK).
    op.add_column(
        "ai_reports",
        sa.Column("owner_user_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        op.f("fk_ai_reports_owner_user_id_users"),
        "ai_reports",
        "users",
        ["owner_user_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_ai_reports_id_owner",
        "ai_reports",
        ["id", "owner_user_id"],
    )
    op.create_check_constraint(
        op.f("ck_ai_reports_private_requires_owner"),
        "ai_reports",
        "visibility <> 'private' OR owner_user_id IS NOT NULL",
    )
    op.create_index(
        "ix_ai_reports_owner_generated",
        "ai_reports",
        ["owner_user_id", sa.literal_column("generated_at DESC")],
        unique=False,
        postgresql_where=sa.text("owner_user_id IS NOT NULL"),
    )

    # 4. Subscriber personal watchlists (strictly per-user; does not alter global ingestion priority).
    op.create_table(
        "user_watchlists",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(asset_id IS NOT NULL) <> (pool_id IS NOT NULL)",
            name=op.f("ck_user_watchlists_exact_one_target"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_watchlists_user_id_users"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_user_watchlists_asset_id_assets"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"], ["pools.id"], name=op.f("fk_user_watchlists_pool_id_pools"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_watchlists")),
    )
    op.create_index(
        "uq_user_watchlists_user_asset",
        "user_watchlists",
        ["user_id", "asset_id"],
        unique=True,
        postgresql_where=sa.text("asset_id IS NOT NULL"),
    )
    op.create_index(
        "uq_user_watchlists_user_pool",
        "user_watchlists",
        ["user_id", "pool_id"],
        unique=True,
        postgresql_where=sa.text("pool_id IS NOT NULL"),
    )
    op.create_index(
        "ix_user_watchlists_user_created",
        "user_watchlists",
        ["user_id", sa.literal_column("created_at DESC")],
        unique=False,
    )

    # 5. Subscriber configurable alert rules.
    op.create_table(
        "user_alert_rules",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "event_types",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "min_severity",
            sa.Text(),
            server_default="warning",
            nullable=False,
        ),
        sa.Column("min_significance_score", sa.Numeric(), nullable=True),
        sa.Column(
            "is_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "NOT (asset_id IS NOT NULL AND pool_id IS NOT NULL)",
            name=op.f("ck_user_alert_rules_target_mutually_exclusive"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(event_types) = 'array'",
            name=op.f("ck_user_alert_rules_event_types_array"),
        ),
        sa.CheckConstraint(
            "min_severity IN ('info', 'warning', 'critical')",
            name=op.f("ck_user_alert_rules_min_severity_valid"),
        ),
        sa.CheckConstraint(
            "min_significance_score IS NULL OR (min_significance_score >= 0 AND min_significance_score <= 100)",
            name=op.f("ck_user_alert_rules_min_significance_range"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_alert_rules_user_id_users"), ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"], ["assets.id"], name=op.f("fk_user_alert_rules_asset_id_assets"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"], ["pools.id"], name=op.f("fk_user_alert_rules_pool_id_pools"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_alert_rules")),
        sa.UniqueConstraint("id", "user_id", name="uq_user_alert_rules_id_user"),
    )
    op.create_index(
        "ix_user_alert_rules_user_enabled",
        "user_alert_rules",
        ["user_id", "is_enabled"],
        unique=False,
    )

    # 6. Append-only alert deliveries with composite tenant FK to user_alert_rules(id, user_id).
    op.create_table(
        "user_alert_deliveries",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rule_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("intelligence_event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "matched_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "triggered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_alert_deliveries_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id", "user_id"],
            ["user_alert_rules.id", "user_alert_rules.user_id"],
            name="fk_user_alert_deliveries_rule_owner",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["intelligence_event_id"],
            ["intelligence_events.id"],
            name=op.f("fk_user_alert_deliveries_intelligence_event_id_intelligence_events"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_alert_deliveries")),
        sa.UniqueConstraint("id", "user_id", name="uq_user_alert_deliveries_id_user"),
        sa.UniqueConstraint(
            "rule_id",
            "intelligence_event_id",
            name="user_alert_deliveries_idempotency",
        ),
    )
    op.create_index(
        "ix_user_alert_deliveries_user_triggered",
        "user_alert_deliveries",
        ["user_id", sa.literal_column("triggered_at DESC")],
        unique=False,
    )

    # 7. Append-only alert acknowledgements with composite tenant FK to user_alert_deliveries(id, user_id).
    op.create_table(
        "user_alert_acknowledgements",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("delivery_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "acknowledged_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_alert_acknowledgements_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["delivery_id", "user_id"],
            ["user_alert_deliveries.id", "user_alert_deliveries.user_id"],
            name="fk_user_alert_acknowledgements_delivery_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_alert_acknowledgements")),
        sa.UniqueConstraint("delivery_id", name="user_alert_acknowledgements_idempotency"),
    )
    op.create_index(
        "ix_user_alert_acknowledgements_user_ack",
        "user_alert_acknowledgements",
        ["user_id", sa.literal_column("acknowledged_at DESC")],
        unique=False,
    )

    # 8. Subscriber private research requests (client idempotency, atomic UTC quota, claim/lease/retry).
    op.create_table(
        "user_research_requests",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("quota_date_utc", sa.Date(), nullable=False),
        sa.Column("client_idempotency_key", sa.Text(), nullable=False),
        sa.Column("report_type", sa.Text(), nullable=False),
        sa.Column("scope_type", sa.Text(), nullable=False),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("custom_instructions", sa.Text(), nullable=True),
        sa.Column("trigger_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="2", nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_retry_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pipeline_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resulting_report_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("failure_kind", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "length(btrim(client_idempotency_key)) BETWEEN 1 AND 128",
            name=op.f("ck_user_research_requests_idempotency_key_len"),
        ),
        sa.CheckConstraint(
            "(report_type IN ('token_research', 'price_movement') "
            "AND scope_type = 'asset' AND asset_id IS NOT NULL AND pool_id IS NULL) "
            "OR (report_type = 'onchain_activity' AND ("
            "(scope_type = 'ecosystem' AND asset_id IS NULL AND pool_id IS NULL) "
            "OR (scope_type = 'pool' AND pool_id IS NOT NULL AND asset_id IS NULL)"
            "))",
            name=op.f("ck_user_research_requests_type_scope_target_valid"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'claimed', 'completed', 'failed')",
            name=op.f("ck_user_research_requests_status_valid"),
        ),
        sa.CheckConstraint(
            "attempts >= 0 AND max_attempts >= 1 AND attempts <= max_attempts",
            name=op.f("ck_user_research_requests_attempts_bounds"),
        ),
        sa.CheckConstraint(
            "lease_expires_at IS NULL OR claimed_at IS NULL OR lease_expires_at > claimed_at",
            name=op.f("ck_user_research_requests_lease_after_claim"),
        ),
        sa.CheckConstraint(
            "failure_kind IS NULL OR failure_kind IN ('transient', 'permanent')",
            name=op.f("ck_user_research_requests_failure_kind_valid"),
        ),
        sa.CheckConstraint(
            "status <> 'completed' OR resulting_report_id IS NOT NULL",
            name=op.f("ck_user_research_requests_completed_requires_report"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_research_requests_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["asset_id"],
            ["assets.id"],
            name=op.f("fk_user_research_requests_asset_id_assets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["pool_id"],
            ["pools.id"],
            name=op.f("fk_user_research_requests_pool_id_pools"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["pipeline_run_id"],
            ["pipeline_runs.id"],
            name=op.f("fk_user_research_requests_pipeline_run_id_pipeline_runs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["resulting_report_id", "user_id"],
            ["ai_reports.id", "ai_reports.owner_user_id"],
            name="fk_user_research_requests_report_owner",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_research_requests")),
        sa.UniqueConstraint("trigger_key", name=op.f("uq_user_research_requests_trigger_key")),
        sa.UniqueConstraint(
            "user_id",
            "client_idempotency_key",
            name="uq_user_research_requests_user_idempotency",
        ),
    )
    op.create_index(
        "ix_user_research_requests_user_created",
        "user_research_requests",
        ["user_id", sa.literal_column("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_user_research_requests_user_quota",
        "user_research_requests",
        ["user_id", "quota_date_utc"],
        unique=False,
    )
    op.create_index(
        "ix_user_research_requests_claimable",
        "user_research_requests",
        ["next_retry_after", "created_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_user_research_requests_stale_lease",
        "user_research_requests",
        ["lease_expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'claimed'"),
    )

    # 9. Defense-in-depth append-only triggers on alert deliveries and acknowledgements.
    op.execute(
        """
        CREATE TRIGGER trg_user_alert_deliveries_append_only
        BEFORE UPDATE OR DELETE ON user_alert_deliveries
        FOR EACH ROW
        EXECUTE FUNCTION prevent_append_only_mutation();
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_user_alert_acknowledgements_append_only
        BEFORE UPDATE OR DELETE ON user_alert_acknowledgements
        FOR EACH ROW
        EXECUTE FUNCTION prevent_append_only_mutation();
        """
    )

    # 10. Least-privilege smip_app grants.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'smip_app') THEN
                REVOKE DELETE, TRUNCATE ON TABLE users, user_research_requests FROM smip_app;
                GRANT SELECT, INSERT, UPDATE ON TABLE users, user_research_requests TO smip_app;

                REVOKE TRUNCATE ON TABLE user_watchlists, user_alert_rules FROM smip_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE user_watchlists, user_alert_rules TO smip_app;

                REVOKE UPDATE, DELETE, TRUNCATE
                    ON TABLE user_alert_deliveries, user_alert_acknowledgements
                    FROM smip_app;
                GRANT SELECT, INSERT
                    ON TABLE user_alert_deliveries, user_alert_acknowledgements
                    TO smip_app;

                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO smip_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_user_alert_acknowledgements_append_only ON user_alert_acknowledgements;"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_user_alert_deliveries_append_only ON user_alert_deliveries;"
    )

    op.drop_index("ix_user_research_requests_stale_lease", table_name="user_research_requests")
    op.drop_index("ix_user_research_requests_claimable", table_name="user_research_requests")
    op.drop_index("ix_user_research_requests_user_quota", table_name="user_research_requests")
    op.drop_index("ix_user_research_requests_user_created", table_name="user_research_requests")
    op.drop_table("user_research_requests")

    op.drop_index("ix_user_alert_acknowledgements_user_ack", table_name="user_alert_acknowledgements")
    op.drop_table("user_alert_acknowledgements")

    op.drop_index("ix_user_alert_deliveries_user_triggered", table_name="user_alert_deliveries")
    op.drop_table("user_alert_deliveries")

    op.drop_index("ix_user_alert_rules_user_enabled", table_name="user_alert_rules")
    op.drop_table("user_alert_rules")

    op.drop_index("ix_user_watchlists_user_created", table_name="user_watchlists")
    op.drop_index("uq_user_watchlists_user_pool", table_name="user_watchlists")
    op.drop_index("uq_user_watchlists_user_asset", table_name="user_watchlists")
    op.drop_table("user_watchlists")

    op.drop_index("ix_ai_reports_owner_generated", table_name="ai_reports")
    op.drop_constraint(op.f("ck_ai_reports_private_requires_owner"), "ai_reports", type_="check")
    op.drop_constraint("uq_ai_reports_id_owner", "ai_reports", type_="unique")
    op.drop_constraint(op.f("fk_ai_reports_owner_user_id_users"), "ai_reports", type_="foreignkey")
    op.drop_column("ai_reports", "owner_user_id")

    op.drop_index("ix_admin_auth_sessions_user_expires", table_name="admin_auth_sessions")
    op.drop_constraint(
        op.f("ck_admin_auth_sessions_active_requires_user"),
        "admin_auth_sessions",
        type_="check",
    )
    op.drop_constraint(
        op.f("fk_admin_auth_sessions_user_id_users"),
        "admin_auth_sessions",
        type_="foreignkey",
    )
    op.drop_column("admin_auth_sessions", "user_id")

    op.drop_index("ix_users_role_active", table_name="users")
    op.drop_table("users")
