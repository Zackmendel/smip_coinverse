"""Add PostgreSQL-backed admin_auth_challenges and admin_auth_sessions tables for V2.4 wallet auth.

Revision ID: 0013_admin_wallet_auth
Revises: 0012_hierarchical_reporting
Create Date: 2026-12-12 20:00:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0013_admin_wallet_auth"
down_revision: Union[str, Sequence[str], None] = "0012_hierarchical_reporting"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "admin_auth_challenges",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("nonce", sa.Text(), nullable=False),
        sa.Column("wallet_address", sa.Text(), nullable=False),
        sa.Column("domain", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "expires_at > issued_at",
            name=op.f("ck_admin_auth_challenges_expires_after_issued"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_auth_challenges")),
        sa.UniqueConstraint("nonce", name=op.f("uq_admin_auth_challenges_nonce")),
    )
    op.create_index(
        "ix_admin_auth_challenges_wallet_expires",
        "admin_auth_challenges",
        ["wallet_address", sa.literal_column("expires_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_admin_auth_challenges_expires",
        "admin_auth_challenges",
        ["expires_at"],
        unique=False,
    )

    op.create_table(
        "admin_auth_sessions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("csrf_token", sa.Text(), nullable=False),
        sa.Column("wallet_address", sa.Text(), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "expires_at > issued_at",
            name=op.f("ck_admin_auth_sessions_expires_after_issued"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_auth_sessions")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_admin_auth_sessions_token_hash")),
    )
    op.create_index(
        "ix_admin_auth_sessions_wallet_expires",
        "admin_auth_sessions",
        ["wallet_address", sa.literal_column("expires_at DESC")],
        unique=False,
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'smip_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE admin_auth_challenges, admin_auth_sessions TO smip_app;
            END IF;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_index("ix_admin_auth_sessions_wallet_expires", table_name="admin_auth_sessions")
    op.drop_table("admin_auth_sessions")
    op.drop_index("ix_admin_auth_challenges_expires", table_name="admin_auth_challenges")
    op.drop_index("ix_admin_auth_challenges_wallet_expires", table_name="admin_auth_challenges")
    op.drop_table("admin_auth_challenges")
