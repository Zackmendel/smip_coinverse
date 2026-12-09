"""0005 raw response traceability: link normalized observation rows to raw_api_responses.id

Adds nullable `raw_api_response_id BIGINT REFERENCES raw_api_responses(id) ON DELETE SET NULL`
and supporting lookup indexes to the six normalized observation tables:
- token_market_snapshots
- pool_snapshots
- ohlcv_candles
- pool_trades
- token_holder_snapshots
- news_items

Revision ID: 0005_raw_response_traceability
Revises: 0004_append_only_audit_records
Create Date: 2026-12-09
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005_raw_response_traceability"
down_revision: Union[str, Sequence[str], None] = "0004_append_only_audit_records"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TARGET_TABLES: tuple[str, ...] = (
    "token_market_snapshots",
    "pool_snapshots",
    "ohlcv_candles",
    "pool_trades",
    "token_holder_snapshots",
    "news_items",
)


def upgrade() -> None:
    for table in TARGET_TABLES:
        op.add_column(
            table,
            sa.Column("raw_api_response_id", sa.BigInteger(), nullable=True),
        )
        op.create_foreign_key(
            f"fk_{table}_raw_api_response_id_raw_api_responses",
            table,
            "raw_api_responses",
            ["raw_api_response_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_index(
            f"ix_{table}_raw_api_response_id",
            table,
            ["raw_api_response_id"],
        )


def downgrade() -> None:
    for table in reversed(TARGET_TABLES):
        op.drop_index(f"ix_{table}_raw_api_response_id", table_name=table)
        op.drop_constraint(
            f"fk_{table}_raw_api_response_id_raw_api_responses",
            table,
            type_="foreignkey",
        )
        op.drop_column(table, "raw_api_response_id")
