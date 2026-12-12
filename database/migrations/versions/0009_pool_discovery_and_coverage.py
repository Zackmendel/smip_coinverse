"""Add pool discovery provenance, lifecycle, probation, and retry/backoff fields for V2.1.

Revision ID: 0009_pool_discovery_and_coverage
Revises: 0008_automated_report_triggers
Create Date: 2026-12-12 16:50:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0009_pool_discovery_and_coverage"
down_revision: Union[str, Sequence[str], None] = "0008_automated_report_triggers"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen V1 watchlist identifiers at the V2 migration boundary (commit 86c9fd8).
# Kept inline and immutable so this migration is deterministic and self-contained,
# never depending on external seed files that may change over time.
V1_WATCHLIST_MINT_ADDRESSES: tuple[str, ...] = (
    "So11111111111111111111111111111111111111112",  # WSOL (SOL)
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
)
V1_WATCHLIST_POOL_ADDRESSES: tuple[str, ...] = (
    "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2",  # Raydium SOL / USDC
)


def upgrade() -> None:
    # 1. Asset discovery provenance & watchlist flag.
    op.add_column("assets", sa.Column("discovery_source", sa.Text(), nullable=True))
    op.add_column("assets", sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "assets",
        sa.Column("is_watchlist", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )

    # Mark ONLY frozen V1 watchlist mints as `is_watchlist = true` / `'watchlist_seed'`.
    # Any other pre-existing asset (e.g., constituent token upserted by pool ingestion)
    # remains `is_watchlist = false` with `discovery_source = 'legacy_v1'`.
    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            UPDATE assets
            SET discovery_source = 'watchlist_seed',
                discovered_at = created_at,
                is_watchlist = true
            WHERE mint_address IN :mints
            """
        ).bindparams(sa.bindparam("mints", expanding=True)),
        {"mints": list(V1_WATCHLIST_MINT_ADDRESSES)},
    )
    op.execute(
        """
        UPDATE assets
        SET discovery_source = 'legacy_v1',
            discovered_at = created_at
        WHERE discovery_source IS NULL
        """
    )

    # 2. Pool discovery provenance, lifecycle, probation, inactivity, and failure/backoff fields.
    op.add_column("pools", sa.Column("discovery_source", sa.Text(), nullable=True))
    op.add_column("pools", sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "pools",
        sa.Column(
            "monitoring_status",
            sa.Text(),
            server_default=sa.text("'discovered'"),
            nullable=False,
        ),
    )
    op.add_column("pools", sa.Column("monitoring_tier", sa.SmallInteger(), nullable=True))
    op.add_column("pools", sa.Column("exclusion_reason", sa.Text(), nullable=True))
    op.add_column("pools", sa.Column("probation_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pools", sa.Column("probation_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "pools",
        sa.Column(
            "probation_observation_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column("pools", sa.Column("low_activity_since", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pools", sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pools", sa.Column("last_attempted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pools", sa.Column("next_retry_after", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "pools",
        sa.Column(
            "consecutive_failures",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column("pools", sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pools", sa.Column("last_failure_reason", sa.Text(), nullable=True))

    # Backfill existing V1 pools with safe monitored defaults so they are never
    # silently downgraded to inactive or excluded; preserve accurate provenance
    # by distinguishing frozen V1 watchlist pools from any other legacy V1 pools.
    bind.execute(
        sa.text(
            """
            UPDATE pools
            SET discovery_source = 'watchlist_seed',
                discovered_at = created_at,
                monitoring_status = 'monitored',
                monitoring_tier = 1
            WHERE pool_address IN :pools
            """
        ).bindparams(sa.bindparam("pools", expanding=True)),
        {"pools": list(V1_WATCHLIST_POOL_ADDRESSES)},
    )
    op.execute(
        """
        UPDATE pools
        SET discovery_source = 'legacy_v1',
            discovered_at = created_at,
            monitoring_status = 'monitored',
            monitoring_tier = 1
        WHERE discovery_source IS NULL
        """
    )
    op.execute(
        """
        UPDATE pools p
        SET last_observed_at = snap.latest_obs,
            last_attempted_at = snap.latest_obs
        FROM (
            SELECT pool_id, MAX(observed_at) AS latest_obs
            FROM pool_snapshots
            GROUP BY pool_id
        ) snap
        WHERE p.id = snap.pool_id
        """
    )

    # 3. Check constraints on pools.
    op.create_check_constraint(
        "ck_pools_monitoring_status_valid",
        "pools",
        "monitoring_status IN ('discovered', 'probation', 'eligible', 'monitored', 'inactive', 'excluded')",
    )
    op.create_check_constraint(
        "ck_pools_monitoring_tier_valid",
        "pools",
        "monitoring_tier IS NULL OR monitoring_tier IN (1, 2, 3)",
    )
    op.create_check_constraint(
        "ck_pools_probation_obs_non_negative",
        "pools",
        "probation_observation_count >= 0",
    )
    op.create_check_constraint(
        "ck_pools_consecutive_failures_non_negative",
        "pools",
        "consecutive_failures >= 0",
    )
    op.create_check_constraint(
        "ck_pools_probation_window_valid",
        "pools",
        "probation_expires_at IS NULL OR probation_started_at IS NULL OR probation_expires_at >= probation_started_at",
    )

    # 4. Indexes for lifecycle, probation expiry, and fairness/backoff selection.
    op.create_index(
        "ix_pools_monitoring_status_tier_observed",
        "pools",
        ["monitoring_status", "monitoring_tier", "last_observed_at"],
        unique=False,
    )
    op.create_index(
        "ix_pools_monitoring_retry_cursor",
        "pools",
        ["monitoring_status", "next_retry_after", "last_attempted_at"],
        unique=False,
    )
    op.create_index(
        "ix_pools_probation_expires_at",
        "pools",
        ["probation_expires_at"],
        unique=False,
        postgresql_where=sa.text("monitoring_status = 'probation'"),
    )


def downgrade() -> None:
    op.drop_index("ix_pools_probation_expires_at", table_name="pools")
    op.drop_index("ix_pools_monitoring_retry_cursor", table_name="pools")
    op.drop_index("ix_pools_monitoring_status_tier_observed", table_name="pools")

    op.drop_constraint("ck_pools_probation_window_valid", "pools", type_="check")
    op.drop_constraint("ck_pools_consecutive_failures_non_negative", "pools", type_="check")
    op.drop_constraint("ck_pools_probation_obs_non_negative", "pools", type_="check")
    op.drop_constraint("ck_pools_monitoring_tier_valid", "pools", type_="check")
    op.drop_constraint("ck_pools_monitoring_status_valid", "pools", type_="check")

    op.drop_column("pools", "last_failure_reason")
    op.drop_column("pools", "last_failure_at")
    op.drop_column("pools", "consecutive_failures")
    op.drop_column("pools", "next_retry_after")
    op.drop_column("pools", "last_attempted_at")
    op.drop_column("pools", "last_observed_at")
    op.drop_column("pools", "low_activity_since")
    op.drop_column("pools", "probation_observation_count")
    op.drop_column("pools", "probation_expires_at")
    op.drop_column("pools", "probation_started_at")
    op.drop_column("pools", "exclusion_reason")
    op.drop_column("pools", "monitoring_tier")
    op.drop_column("pools", "monitoring_status")
    op.drop_column("pools", "discovered_at")
    op.drop_column("pools", "discovery_source")

    op.drop_column("assets", "is_watchlist")
    op.drop_column("assets", "discovered_at")
    op.drop_column("assets", "discovery_source")
