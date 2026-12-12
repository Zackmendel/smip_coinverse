"""Add independent deep-detail scheduling cursor to pools for fair Tier 1/2 rotation.

Revision ID: 0010_pool_deep_detail_cursor
Revises: 0009_pool_discovery_and_coverage
Create Date: 2026-12-12 18:05:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0010_pool_deep_detail_cursor"
down_revision: Union[str, Sequence[str], None] = "0009_pool_discovery_and_coverage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "pools",
        sa.Column("last_deep_detail_attempted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_pools_deep_detail_cursor",
        "pools",
        ["monitoring_tier", "last_deep_detail_attempted_at"],
        unique=False,
        postgresql_where=sa.text("monitoring_status IN ('eligible', 'monitored')"),
    )


def downgrade() -> None:
    op.drop_index("ix_pools_deep_detail_cursor", table_name="pools")
    op.drop_column("pools", "last_deep_detail_attempted_at")
