"""Read-only REST endpoints for V2.5 deterministic Market Sentiment snapshots."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session
from backend.api.schemas import (
    MarketSentimentLatestResponse,
    MarketSentimentSnapshotOut,
    PaginatedResponse,
    PaginationMeta,
)
from backend.repositories import metrics as metrics_repo

router = APIRouter(prefix="/api/v1/sentiment", tags=["sentiment"])

SENTIMENT_FRESHNESS_SLA_MINUTES = 60


@router.get(
    "/latest",
    response_model=MarketSentimentLatestResponse,
    summary="Latest deterministic composite market sentiment snapshot",
    description=(
        "Returns the latest persisted `smip-sentiment-v1.0` snapshot with explicit freshness, "
        "completeness, tracked-universe coverage, confidence, and limitations disclosures. "
        "Never fabricates a score when data is missing, stale, or insufficient."
    ),
)
async def get_latest_sentiment(
    methodology_version: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
) -> MarketSentimentLatestResponse:
    now_utc = datetime.now(timezone.utc)
    snap = await metrics_repo.get_latest_market_sentiment_snapshot(
        session, methodology_version=methodology_version
    )
    if snap is None:
        return MarketSentimentLatestResponse(
            section_status="empty",
            as_of=None,
            freshness_sla_minutes=SENTIMENT_FRESHNESS_SLA_MINUTES,
            is_stale=False,
            status_reason="No market sentiment snapshot has been computed yet.",
            coverage_note=(
                "Deterministic market sentiment covers SMIP's tracked Solana universe only "
                "(is_exhaustive=False); social sentiment remains deferred."
            ),
            snapshot=None,
        )

    age_min = (now_utc - snap.computed_at).total_seconds() / 60.0
    is_stale = age_min > SENTIMENT_FRESHNESS_SLA_MINUTES
    reasons: list[str] = []
    if is_stale:
        reasons.append(
            f"Latest sentiment snapshot is {age_min:.0f}m old (SLA {SENTIMENT_FRESHNESS_SLA_MINUTES}m)."
        )
    if snap.status == "insufficient_data":
        reasons.append(
            f"Insufficient pillar completeness ({snap.pillar_completeness}); composite score is withheld."
        )

    coverage_note = (
        snap.coverage_metadata.get("coverage_disclosure")
        if isinstance(snap.coverage_metadata, dict)
        else None
    ) or "Computed within SMIP's tracked Solana universe (is_exhaustive=False)."

    return MarketSentimentLatestResponse(
        section_status="stale" if is_stale else "available",
        as_of=snap.computed_at,
        freshness_sla_minutes=SENTIMENT_FRESHNESS_SLA_MINUTES,
        is_stale=is_stale,
        status_reason=" ".join(reasons) if reasons else None,
        coverage_note=coverage_note,
        snapshot=MarketSentimentSnapshotOut.model_validate(snap),
    )


@router.get(
    "/history",
    response_model=PaginatedResponse[MarketSentimentSnapshotOut],
    summary="Bounded historical market sentiment snapshots",
)
async def get_sentiment_history(
    methodology_version: str | None = Query(default=None),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[MarketSentimentSnapshotOut]:
    rows, total = await metrics_repo.list_market_sentiment_snapshots(
        session,
        methodology_version=methodology_version,
        start=start,
        end=end,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[MarketSentimentSnapshotOut](
        items=[MarketSentimentSnapshotOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(
            limit=limit,
            offset=offset,
            total=total,
            has_more=(offset + len(rows)) < total,
        ),
    )
