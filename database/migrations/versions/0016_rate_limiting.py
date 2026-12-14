"""Add V2.7-C1 PostgreSQL UNLOGGED distributed rate-limit bucket table.

Revision ID: 0016_rate_limiting
Revises: 0015_subscriber_workspace
Create Date: 2026-12-14 11:45:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0016_rate_limiting"
down_revision: Union[str, Sequence[str], None] = "0015_subscriber_workspace"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # UNLOGGED table avoids WAL overhead for high-frequency fixed-window counters while
    # sharing state across Uvicorn workers. Accepted limitation: an unclean PostgreSQL
    # crash/restart resets UNLOGGED rate-limit buckets.
    op.execute(
        """
        CREATE UNLOGGED TABLE api_rate_limit_buckets (
            bucket_key TEXT NOT NULL,
            window_start TIMESTAMPTZ NOT NULL,
            window_expires_at TIMESTAMPTZ NOT NULL,
            request_count INTEGER NOT NULL DEFAULT 1,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT pk_api_rate_limit_buckets PRIMARY KEY (bucket_key, window_start),
            CONSTRAINT ck_api_rate_limit_buckets_key_len
                CHECK (length(btrim(bucket_key)) BETWEEN 1 AND 128),
            CONSTRAINT ck_api_rate_limit_buckets_count_positive
                CHECK (request_count >= 1),
            CONSTRAINT ck_api_rate_limit_buckets_window_valid
                CHECK (window_expires_at > window_start)
        );
        """
    )
    op.create_index(
        "ix_api_rate_limit_buckets_expires",
        "api_rate_limit_buckets",
        ["window_expires_at"],
    )

    # Grant least-privilege DML on api_rate_limit_buckets to smip_app.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'smip_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE api_rate_limit_buckets TO smip_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_index("ix_api_rate_limit_buckets_expires", table_name="api_rate_limit_buckets")
    op.drop_table("api_rate_limit_buckets")
