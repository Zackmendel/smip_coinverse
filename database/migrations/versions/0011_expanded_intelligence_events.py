"""Add significance scoring, grouping, observation windows, rule version, and confidence metadata to intelligence_events.

Revision ID: 0011_expanded_intelligence
Revises: 0010_pool_deep_detail_cursor
Create Date: 2026-12-12 18:50:00+00:00
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# Note: Alembic's default alembic_version.version_num is VARCHAR(32);
# '0011_expanded_intelligence' (26 chars) fits within the 32-char limit.
revision: str = "0011_expanded_intelligence"
down_revision: Union[str, Sequence[str], None] = "0010_pool_deep_detail_cursor"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Additive columns on intelligence_events. Historical V1 rows remain NULL for
    # significance_score, significance_tier, observation_window_*, and event_group_key
    # (never fabricated), with rule_version='v1' and confidence_meta='{}'.
    op.add_column(
        "intelligence_events",
        sa.Column("significance_score", sa.Numeric(), nullable=True),
    )
    op.add_column(
        "intelligence_events",
        sa.Column("significance_tier", sa.Text(), nullable=True),
    )
    op.add_column(
        "intelligence_events",
        sa.Column("rule_version", sa.Text(), server_default=sa.text("'v1'"), nullable=False),
    )
    op.add_column(
        "intelligence_events",
        sa.Column("observation_window_start", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "intelligence_events",
        sa.Column("observation_window_end", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "intelligence_events",
        sa.Column("event_group_key", sa.Text(), nullable=True),
    )
    op.add_column(
        "intelligence_events",
        sa.Column(
            "confidence_meta",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )

    op.create_check_constraint(
        "ck_intelligence_events_significance_score_range",
        "intelligence_events",
        "significance_score IS NULL OR (significance_score >= 0 AND significance_score <= 100)",
    )
    op.create_check_constraint(
        "ck_intelligence_events_significance_tier_valid",
        "intelligence_events",
        "significance_tier IS NULL OR significance_tier IN ('detected_condition', 'meaningful_event', 'report_worthy')",
    )
    op.create_check_constraint(
        "ck_intelligence_events_observation_window_valid",
        "intelligence_events",
        "observation_window_start IS NULL OR observation_window_end IS NULL OR observation_window_end >= observation_window_start",
    )

    op.create_index(
        "ix_intelligence_events_group_detected",
        "intelligence_events",
        ["event_group_key", sa.literal_column("detected_at DESC")],
        unique=False,
    )
    op.create_index(
        "ix_intelligence_events_significance_detected",
        "intelligence_events",
        ["significance_tier", sa.literal_column("detected_at DESC")],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_intelligence_events_significance_detected", table_name="intelligence_events")
    op.drop_index("ix_intelligence_events_group_detected", table_name="intelligence_events")

    op.drop_constraint(
        "ck_intelligence_events_observation_window_valid", "intelligence_events", type_="check"
    )
    op.drop_constraint(
        "ck_intelligence_events_significance_tier_valid", "intelligence_events", type_="check"
    )
    op.drop_constraint(
        "ck_intelligence_events_significance_score_range", "intelligence_events", type_="check"
    )

    op.drop_column("intelligence_events", "confidence_meta")
    op.drop_column("intelligence_events", "event_group_key")
    op.drop_column("intelligence_events", "observation_window_end")
    op.drop_column("intelligence_events", "observation_window_start")
    op.drop_column("intelligence_events", "rule_version")
    op.drop_column("intelligence_events", "significance_tier")
    op.drop_column("intelligence_events", "significance_score")
