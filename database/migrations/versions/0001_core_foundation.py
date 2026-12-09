"""0001 core foundation: registry, provenance, and market/pool snapshots

Revision ID: 0001_core_foundation
Revises: None
Create Date: 2026-12-09
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_core_foundation"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    op.create_table(
        "assets",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("mint_address", sa.String(length=64), nullable=False),
        sa.Column("coingecko_id", sa.Text(), nullable=True),
        sa.Column("symbol", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("decimals", sa.SmallInteger(), nullable=True),
        sa.Column("total_supply", sa.Numeric(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_assets"),
        sa.UniqueConstraint("mint_address", name="uq_assets_mint_address"),
        sa.UniqueConstraint("coingecko_id", name="uq_assets_coingecko_id"),
    )

    op.create_table(
        "dexes",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_dexes"),
        sa.UniqueConstraint("slug", name="uq_dexes_slug"),
    )

    op.create_table(
        "pools",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("pool_address", sa.String(length=64), nullable=False),
        sa.Column("dex_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("network", sa.Text(), server_default=sa.text("'solana'"), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("pool_fee_pct", sa.Numeric(), nullable=True),
        sa.Column("pool_created_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["dex_id"], ["dexes.id"], name="fk_pools_dex_id_dexes", ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_pools"),
        sa.UniqueConstraint("pool_address", name="uq_pools_pool_address"),
    )

    op.create_table(
        "token_pools",
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_position", sa.SmallInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("token_position IN (0, 1)", name="ck_token_pools_token_position_valid"),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], name="fk_token_pools_asset_id_assets", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["pool_id"], ["pools.id"], name="fk_token_pools_pool_id_pools", ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("asset_id", "pool_id", name="pk_token_pools"),
    )
    op.create_index("ix_token_pools_pool_position", "token_pools", ["pool_id", "token_position"])

    op.create_table(
        "ingestion_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("job_name", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'running'"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("records_written", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint("status IN ('running', 'success', 'partial', 'failed')", name="ck_ingestion_runs_status_valid"),
        sa.PrimaryKeyConstraint("id", name="pk_ingestion_runs"),
    )
    op.create_index(
        "ix_ingestion_runs_job_started",
        "ingestion_runs",
        ["job_name", sa.text("started_at DESC")],
    )

    op.create_table(
        "raw_api_responses",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("endpoint", sa.Text(), nullable=False),
        sa.Column("request_params", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("http_status", sa.SmallInteger(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["ingestion_runs.id"],
            name="fk_raw_api_responses_ingestion_run_id_ingestion_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_raw_api_responses"),
    )
    op.create_index(
        "ix_raw_api_responses_source_endpoint_fetched",
        "raw_api_responses",
        ["source", "endpoint", sa.text("fetched_at DESC")],
    )

    op.create_table(
        "token_market_snapshots",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("aggregated_price_usd", sa.Numeric(), nullable=True),
        sa.Column("aggregated_market_cap_usd", sa.Numeric(), nullable=True),
        sa.Column("aggregated_fdv_usd", sa.Numeric(), nullable=True),
        sa.Column("aggregated_volume_24h_usd", sa.Numeric(), nullable=True),
        sa.Column("price_change_24h_pct", sa.Numeric(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], name="fk_token_market_snapshots_asset_id_assets", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["ingestion_runs.id"],
            name="fk_token_market_snapshots_ingestion_run_id_ingestion_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_token_market_snapshots"),
        sa.UniqueConstraint("asset_id", "source", "observed_at", name="token_market_snapshots_idempotency"),
    )
    op.create_index(
        "ix_token_market_snapshots_asset_observed",
        "token_market_snapshots",
        ["asset_id", sa.text("observed_at DESC")],
    )

    op.create_table(
        "pool_snapshots",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("pool_base_price_usd", sa.Numeric(), nullable=True),
        sa.Column("pool_quote_price_usd", sa.Numeric(), nullable=True),
        sa.Column("pool_liquidity_usd", sa.Numeric(), nullable=True),
        sa.Column("pool_volume_24h_usd", sa.Numeric(), nullable=True),
        sa.Column("pool_volume_1h_usd", sa.Numeric(), nullable=True),
        sa.Column("pool_fdv_usd", sa.Numeric(), nullable=True),
        sa.Column("pool_market_cap_usd", sa.Numeric(), nullable=True),
        sa.Column("buys_24h", sa.Integer(), nullable=True),
        sa.Column("sells_24h", sa.Integer(), nullable=True),
        sa.Column("unique_traders_24h", sa.Integer(), nullable=True),
        sa.Column("price_change_24h_pct", sa.Numeric(), nullable=True),
        sa.Column("locked_liquidity_pct", sa.Numeric(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["pool_id"], ["pools.id"], name="fk_pool_snapshots_pool_id_pools", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["ingestion_runs.id"],
            name="fk_pool_snapshots_ingestion_run_id_ingestion_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_pool_snapshots"),
        sa.UniqueConstraint("pool_id", "source", "observed_at", name="pool_snapshots_idempotency"),
    )
    op.create_index(
        "ix_pool_snapshots_pool_observed",
        "pool_snapshots",
        ["pool_id", sa.text("observed_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_pool_snapshots_pool_observed", table_name="pool_snapshots")
    op.drop_table("pool_snapshots")

    op.drop_index("ix_token_market_snapshots_asset_observed", table_name="token_market_snapshots")
    op.drop_table("token_market_snapshots")

    op.drop_index("ix_raw_api_responses_source_endpoint_fetched", table_name="raw_api_responses")
    op.drop_table("raw_api_responses")

    op.drop_index("ix_ingestion_runs_job_started", table_name="ingestion_runs")
    op.drop_table("ingestion_runs")

    op.drop_index("ix_token_pools_pool_position", table_name="token_pools")
    op.drop_table("token_pools")

    op.drop_table("pools")
    op.drop_table("dexes")
    op.drop_table("assets")
