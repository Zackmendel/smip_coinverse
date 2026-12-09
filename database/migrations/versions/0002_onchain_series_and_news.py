"""0002 onchain series and news: OHLCV candles, pool trades, holder snapshots, news items

Revision ID: 0002_onchain_series_and_news
Revises: 0001_core_foundation
Create Date: 2026-12-09
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_onchain_series_and_news"
down_revision: Union[str, Sequence[str], None] = "0001_core_foundation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ohlcv_candles",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("timeframe", sa.Text(), nullable=False),
        sa.Column("open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", sa.Numeric(), nullable=False),
        sa.Column("high", sa.Numeric(), nullable=False),
        sa.Column("low", sa.Numeric(), nullable=False),
        sa.Column("close", sa.Numeric(), nullable=False),
        sa.Column("pool_volume_usd", sa.Numeric(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("timeframe IN ('minute', 'hour', 'day')", name="ck_ohlcv_candles_timeframe_valid"),
        sa.ForeignKeyConstraint(["pool_id"], ["pools.id"], name="fk_ohlcv_candles_pool_id_pools", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["ingestion_runs.id"],
            name="fk_ohlcv_candles_ingestion_run_id_ingestion_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ohlcv_candles"),
        sa.UniqueConstraint("pool_id", "timeframe", "source", "open_time", name="ohlcv_candles_idempotency"),
    )
    op.create_index(
        "ix_ohlcv_candles_pool_tf_time",
        "ohlcv_candles",
        ["pool_id", "timeframe", sa.text("open_time DESC")],
    )

    op.create_table(
        "pool_trades",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("pool_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("external_trade_id", sa.Text(), nullable=False),
        sa.Column("tx_hash", sa.String(length=128), nullable=False),
        sa.Column("block_number", sa.BigInteger(), nullable=True),
        sa.Column("tx_from_address", sa.String(length=64), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("from_token_address", sa.String(length=64), nullable=True),
        sa.Column("to_token_address", sa.String(length=64), nullable=True),
        sa.Column("from_token_amount", sa.Numeric(), nullable=True),
        sa.Column("to_token_amount", sa.Numeric(), nullable=True),
        sa.Column("price_from_usd", sa.Numeric(), nullable=True),
        sa.Column("price_to_usd", sa.Numeric(), nullable=True),
        sa.Column("pool_volume_usd", sa.Numeric(), nullable=True),
        sa.Column("is_anomalous", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("traded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("kind IN ('buy', 'sell')", name="ck_pool_trades_kind_valid"),
        sa.ForeignKeyConstraint(["pool_id"], ["pools.id"], name="fk_pool_trades_pool_id_pools", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["ingestion_runs.id"],
            name="fk_pool_trades_ingestion_run_id_ingestion_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_pool_trades"),
        sa.UniqueConstraint("pool_id", "source", "external_trade_id", name="pool_trades_idempotency"),
    )
    op.create_index("ix_pool_trades_pool_traded", "pool_trades", ["pool_id", sa.text("traded_at DESC")])
    op.create_index("ix_pool_trades_tx_hash", "pool_trades", ["tx_hash"])

    op.create_table(
        "token_holder_snapshots",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("asset_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("subject_type", sa.Text(), nullable=False),
        sa.Column("subject_address", sa.String(length=64), nullable=False),
        sa.Column("token_account_address", sa.String(length=64), nullable=True),
        sa.Column("owner_address", sa.String(length=64), nullable=True),
        sa.Column("rank", sa.SmallInteger(), nullable=True),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("is_lp_or_program", sa.Boolean(), nullable=True),
        sa.Column("amount", sa.Numeric(), nullable=True),
        sa.Column("pct_supply", sa.Numeric(), nullable=True),
        sa.Column("value_usd", sa.Numeric(), nullable=True),
        sa.Column("total_supply_snapshot", sa.Numeric(), nullable=True),
        sa.Column("slot", sa.BigInteger(), nullable=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "subject_type IN ('token_account', 'wallet_owner', 'provider_unclassified')",
            name="ck_token_holder_snapshots_subject_type_valid",
        ),
        sa.CheckConstraint(
            "(subject_type <> 'wallet_owner') OR (owner_address IS NOT NULL)",
            name="ck_token_holder_snapshots_wallet_owner_requires_owner_address",
        ),
        sa.CheckConstraint(
            "(subject_type <> 'token_account') OR (token_account_address IS NOT NULL)",
            name="ck_token_holder_snapshots_token_account_requires_account_address",
        ),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], name="fk_token_holder_snapshots_asset_id_assets", ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["ingestion_runs.id"],
            name="fk_token_holder_snapshots_ingestion_run_id_ingestion_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_token_holder_snapshots"),
        sa.UniqueConstraint(
            "asset_id",
            "source",
            "subject_type",
            "subject_address",
            "observed_at",
            name="token_holder_snapshots_idempotency",
        ),
    )
    op.create_index(
        "ix_token_holder_snapshots_asset_observed_rank",
        "token_holder_snapshots",
        ["asset_id", sa.text("observed_at DESC"), "rank"],
    )

    op.create_table(
        "news_items",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("ingestion_run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source_name", sa.Text(), nullable=True),
        sa.Column("author", sa.Text(), nullable=True),
        sa.Column("image_url", sa.Text(), nullable=True),
        sa.Column("item_type", sa.Text(), nullable=True),
        sa.Column("related_coin_ids", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source", sa.Text(), server_default=sa.text("'coingecko'"), nullable=False),
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["ingestion_runs.id"],
            name="fk_news_items_ingestion_run_id_ingestion_runs",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_news_items"),
        sa.UniqueConstraint("url", name="uq_news_items_url"),
    )
    op.create_index("ix_news_items_published_at", "news_items", [sa.text("published_at DESC")])


def downgrade() -> None:
    op.drop_index("ix_news_items_published_at", table_name="news_items")
    op.drop_table("news_items")

    op.drop_index("ix_token_holder_snapshots_asset_observed_rank", table_name="token_holder_snapshots")
    op.drop_table("token_holder_snapshots")

    op.drop_index("ix_pool_trades_tx_hash", table_name="pool_trades")
    op.drop_index("ix_pool_trades_pool_traded", table_name="pool_trades")
    op.drop_table("pool_trades")

    op.drop_index("ix_ohlcv_candles_pool_tf_time", table_name="ohlcv_candles")
    op.drop_table("ohlcv_candles")
