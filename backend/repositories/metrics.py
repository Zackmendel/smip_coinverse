"""Idempotent persistence and historical read queries for V2.5 sentiment & on-chain snapshots."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ingestion.timestamps import require_utc_datetime
from backend.models.metrics import (
    DEFAULT_SENTIMENT_METHODOLOGY_VERSION,
    MarketSentimentSnapshot,
    OnchainActivitySnapshot,
)


def _require_decimal(value: Decimal, *, field_name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must be a Decimal (got {type(value).__name__}).")
    if not value.is_finite():
        raise ValueError(f"{field_name} must be a finite Decimal.")
    return value


def _require_optional_decimal(value: Decimal | None, *, field_name: str) -> Decimal | None:
    if value is None:
        return None
    return _require_decimal(value, field_name=field_name)


def _reject_floats_in_json(obj: Any, *, field_name: str) -> None:
    """Recursively reject binary floats inside JSONB payloads to preserve exact Decimal precision."""
    if isinstance(obj, float):
        raise TypeError(f"{field_name} must not contain binary float values; serialize Decimals as strings.")
    if isinstance(obj, dict):
        for key, val in obj.items():
            _reject_floats_in_json(val, field_name=f"{field_name}.{key}")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _reject_floats_in_json(item, field_name=f"{field_name}[{idx}]")


async def persist_market_sentiment_snapshot(
    session: AsyncSession,
    *,
    computed_at: datetime,
    window_start: datetime,
    window_end: datetime,
    status: str,
    pillar_completeness: Decimal,
    confidence: str,
    methodology_version: str = DEFAULT_SENTIMENT_METHODOLOGY_VERSION,
    composite_score: Decimal | None = None,
    classification: str | None = None,
    contributing_indicators: dict[str, Any] | None = None,
    coverage_metadata: dict[str, Any] | None = None,
    limitations: list[Any] | None = None,
) -> tuple[MarketSentimentSnapshot, bool]:
    """Idempotently persist an immutable MarketSentimentSnapshot.

    Uses PostgreSQL `ON CONFLICT DO NOTHING` on `(methodology_version, window_start, window_end)`
    so historical snapshots are never silently overwritten. Returns `(snapshot, created)`.
    """
    computed_utc = require_utc_datetime(computed_at, field_name="computed_at")
    start_utc = require_utc_datetime(window_start, field_name="window_start")
    end_utc = require_utc_datetime(window_end, field_name="window_end")
    completeness_dec = _require_decimal(pillar_completeness, field_name="pillar_completeness")
    score_dec = _require_optional_decimal(composite_score, field_name="composite_score")

    indicators_payload = contributing_indicators if contributing_indicators is not None else {}
    coverage_payload = coverage_metadata if coverage_metadata is not None else {}
    limitations_payload = limitations if limitations is not None else []
    _reject_floats_in_json(indicators_payload, field_name="contributing_indicators")
    _reject_floats_in_json(coverage_payload, field_name="coverage_metadata")
    _reject_floats_in_json(limitations_payload, field_name="limitations")

    insert_stmt = (
        pg_insert(MarketSentimentSnapshot)
        .values(
            computed_at=computed_utc,
            window_start=start_utc,
            window_end=end_utc,
            methodology_version=methodology_version,
            status=status,
            composite_score=score_dec,
            classification=classification,
            pillar_completeness=completeness_dec,
            confidence=confidence,
            contributing_indicators=indicators_payload,
            coverage_metadata=coverage_payload,
            limitations=limitations_payload,
        )
        .on_conflict_do_nothing(constraint="market_sentiment_snapshots_idempotency")
        .returning(MarketSentimentSnapshot)
    )
    inserted = (await session.execute(insert_stmt)).scalar_one_or_none()
    if inserted is not None:
        return inserted, True

    existing_stmt = select(MarketSentimentSnapshot).where(
        MarketSentimentSnapshot.methodology_version == methodology_version,
        MarketSentimentSnapshot.window_start == start_utc,
        MarketSentimentSnapshot.window_end == end_utc,
    )
    existing = (await session.execute(existing_stmt)).scalar_one()
    return existing, False


async def get_latest_market_sentiment_snapshot(
    session: AsyncSession,
    *,
    methodology_version: str | None = None,
) -> MarketSentimentSnapshot | None:
    """Return the most recently computed MarketSentimentSnapshot (optionally scoped by methodology)."""
    stmt = select(MarketSentimentSnapshot)
    if methodology_version is not None:
        stmt = stmt.where(MarketSentimentSnapshot.methodology_version == methodology_version)
    stmt = stmt.order_by(
        desc(MarketSentimentSnapshot.computed_at),
        desc(MarketSentimentSnapshot.id),
    ).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_market_sentiment_snapshots(
    session: AsyncSession,
    *,
    methodology_version: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[MarketSentimentSnapshot], int]:
    """Return bounded historical MarketSentimentSnapshot rows ordered newest-first plus total count."""
    bounded_limit = max(1, min(limit, 500))
    bounded_offset = max(0, offset)

    base = select(MarketSentimentSnapshot)
    if methodology_version is not None:
        base = base.where(MarketSentimentSnapshot.methodology_version == methodology_version)
    if start is not None:
        base = base.where(
            MarketSentimentSnapshot.computed_at >= require_utc_datetime(start, field_name="start")
        )
    if end is not None:
        base = base.where(
            MarketSentimentSnapshot.computed_at <= require_utc_datetime(end, field_name="end")
        )

    count_stmt = select(func.count()).select_from(base.subquery())
    total = int((await session.execute(count_stmt)).scalar_one())

    rows = (
        await session.execute(
            base.order_by(
                desc(MarketSentimentSnapshot.computed_at),
                desc(MarketSentimentSnapshot.id),
            )
            .limit(bounded_limit)
            .offset(bounded_offset)
        )
    ).scalars().all()
    return list(rows), total


async def persist_onchain_activity_snapshot(
    session: AsyncSession,
    *,
    computed_at: datetime,
    window_start: datetime,
    window_end: datetime,
    activity_scope: str,
    source_provider: str,
    is_exhaustive: bool = False,
    is_stale: bool = False,
    metrics_json: dict[str, Any] | None = None,
    coverage_metadata: dict[str, Any] | None = None,
    limitations: list[Any] | None = None,
) -> tuple[OnchainActivitySnapshot, bool]:
    """Idempotently persist an immutable OnchainActivitySnapshot.

    Uses PostgreSQL `ON CONFLICT DO NOTHING` on
    `(activity_scope, source_provider, window_start, window_end)` so historical
    snapshots are never silently overwritten. Returns `(snapshot, created)`.
    """
    computed_utc = require_utc_datetime(computed_at, field_name="computed_at")
    start_utc = require_utc_datetime(window_start, field_name="window_start")
    end_utc = require_utc_datetime(window_end, field_name="window_end")

    metrics_payload = metrics_json if metrics_json is not None else {}
    coverage_payload = coverage_metadata if coverage_metadata is not None else {}
    limitations_payload = limitations if limitations is not None else []
    _reject_floats_in_json(metrics_payload, field_name="metrics_json")
    _reject_floats_in_json(coverage_payload, field_name="coverage_metadata")
    _reject_floats_in_json(limitations_payload, field_name="limitations")

    insert_stmt = (
        pg_insert(OnchainActivitySnapshot)
        .values(
            computed_at=computed_utc,
            window_start=start_utc,
            window_end=end_utc,
            activity_scope=activity_scope,
            source_provider=source_provider,
            is_exhaustive=is_exhaustive,
            is_stale=is_stale,
            metrics_json=metrics_payload,
            coverage_metadata=coverage_payload,
            limitations=limitations_payload,
        )
        .on_conflict_do_nothing(constraint="onchain_activity_snapshots_idempotency")
        .returning(OnchainActivitySnapshot)
    )
    inserted = (await session.execute(insert_stmt)).scalar_one_or_none()
    if inserted is not None:
        return inserted, True

    existing_stmt = select(OnchainActivitySnapshot).where(
        OnchainActivitySnapshot.activity_scope == activity_scope,
        OnchainActivitySnapshot.source_provider == source_provider,
        OnchainActivitySnapshot.window_start == start_utc,
        OnchainActivitySnapshot.window_end == end_utc,
    )
    existing = (await session.execute(existing_stmt)).scalar_one()
    return existing, False


async def get_latest_onchain_activity_snapshot(
    session: AsyncSession,
    *,
    activity_scope: str,
    source_provider: str | None = None,
) -> OnchainActivitySnapshot | None:
    """Return the most recently computed OnchainActivitySnapshot for the requested activity_scope."""
    stmt = select(OnchainActivitySnapshot).where(
        OnchainActivitySnapshot.activity_scope == activity_scope
    )
    if source_provider is not None:
        stmt = stmt.where(OnchainActivitySnapshot.source_provider == source_provider)
    stmt = stmt.order_by(
        desc(OnchainActivitySnapshot.computed_at),
        desc(OnchainActivitySnapshot.id),
    ).limit(1)
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_onchain_activity_snapshots(
    session: AsyncSession,
    *,
    activity_scope: str | None = None,
    source_provider: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[OnchainActivitySnapshot], int]:
    """Return bounded historical OnchainActivitySnapshot rows ordered newest-first plus total count."""
    bounded_limit = max(1, min(limit, 500))
    bounded_offset = max(0, offset)

    base = select(OnchainActivitySnapshot)
    if activity_scope is not None:
        base = base.where(OnchainActivitySnapshot.activity_scope == activity_scope)
    if source_provider is not None:
        base = base.where(OnchainActivitySnapshot.source_provider == source_provider)
    if start is not None:
        base = base.where(
            OnchainActivitySnapshot.computed_at >= require_utc_datetime(start, field_name="start")
        )
    if end is not None:
        base = base.where(
            OnchainActivitySnapshot.computed_at <= require_utc_datetime(end, field_name="end")
        )

    count_stmt = select(func.count()).select_from(base.subquery())
    total = int((await session.execute(count_stmt)).scalar_one())

    rows = (
        await session.execute(
            base.order_by(
                desc(OnchainActivitySnapshot.computed_at),
                desc(OnchainActivitySnapshot.id),
            )
            .limit(bounded_limit)
            .offset(bounded_offset)
        )
    ).scalars().all()
    return list(rows), total
