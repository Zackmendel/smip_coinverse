"""Add destination support and active-target uniqueness to report_publications.

Revision ID: 0006_publication_destinations
Revises: 0005_raw_response_traceability
Create Date: 2026-12-11 12:18:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0006_publication_destinations"
down_revision: Union[str, Sequence[str], None] = "0005_raw_response_traceability"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "report_publications",
        sa.Column("destination", sa.Text(), nullable=False, server_default="channel"),
    )
    op.create_check_constraint(
        "ck_report_publications_destination_valid",
        "report_publications",
        "channel <> 'telegram' OR destination IN ('channel', 'private_chat')",
    )
    op.create_index(
        "ix_report_publications_report_channel_dest",
        "report_publications",
        ["report_id", "channel", "destination"],
    )
    op.create_index(
        "uq_report_publications_active_target",
        "report_publications",
        ["report_id", "channel", "destination"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'published')"),
    )


def downgrade() -> None:
    op.drop_index("uq_report_publications_active_target", table_name="report_publications")
    op.drop_index("ix_report_publications_report_channel_dest", table_name="report_publications")
    op.drop_constraint(
        "ck_report_publications_destination_valid",
        "report_publications",
        type_="check",
    )
    op.drop_column("report_publications", "destination")
