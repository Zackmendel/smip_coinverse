"""Read-only REST endpoints for V2.5 On-Chain Activity & Network Telemetry snapshots."""

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session
from backend.api.schemas import (
    OnchainActivityLatestResponse,
    OnchainActivityScopeLatestOut,
    OnchainActivitySnapshotOut,
    PaginatedResponse,
    PaginationMeta,
)
from backend.repositories import metrics as metrics_repo

router = APIRouter(prefix="/api/v1/onchain/activity", tags=["onchain"])

ONCHAIN_FRESHNESS_SLA_MINUTES = 60


async def _build_scope_latest(
    session: AsyncSession,
    *,
    activity_scope: Literal["dex_aggregate", "network"],
    now_utc: datetime,
) -> OnchainActivityScopeLatestOut:
    snap = await metrics_repo.get_latest_onchain_activity_snapshot(
        session, activity_scope=activity_scope
    )
    if snap is None:
        return OnchainActivityScopeLatestOut(
            section_status="empty",
            activity_scope=activity_scope,
            as_of=None,
            freshness_sla_minutes=ONCHAIN_FRESHNESS_SLA_MINUTES,
            is_stale=False,
            status_reason=f"No persisted on-chain activity snapshot for scope={activity_scope!r} yet.",
            coverage_note=(
                "Tracked DEX pools only (is_exhaustive=False)."
                if activity_scope == "dex_aggregate"
                else "Solana JSON-RPC current throughput telemetry only (total TPS incl. consensus votes)."
            ),
            snapshot=None,
        )

    age_min = (now_utc - snap.computed_at).total_seconds() / 60.0
    effective_stale = snap.is_stale or age_min > ONCHAIN_FRESHNESS_SLA_MINUTES
    reasons: list[str] = []
    if age_min > ONCHAIN_FRESHNESS_SLA_MINUTES:
        reasons.append(
            f"Latest {activity_scope} snapshot is {age_min:.0f}m old (SLA {ONCHAIN_FRESHNESS_SLA_MINUTES}m)."
        )
    if snap.is_stale:
        reasons.append(f"Snapshot {activity_scope} was persisted with stale or incomplete underlying inputs.")

    coverage_note = (
        snap.coverage_metadata.get("coverage_disclosure")
        if isinstance(snap.coverage_metadata, dict)
        else None
    )
    return OnchainActivityScopeLatestOut(
        section_status="stale" if effective_stale else "available",
        activity_scope=activity_scope,
        as_of=snap.computed_at,
        freshness_sla_minutes=ONCHAIN_FRESHNESS_SLA_MINUTES,
        is_stale=effective_stale,
        status_reason=" ".join(reasons) if reasons else None,
        coverage_note=coverage_note,
        snapshot=OnchainActivitySnapshotOut.model_validate(snap),
    )


@router.get(
    "/latest",
    response_model=OnchainActivityLatestResponse,
    summary="Latest Tracked DEX Aggregate and Solana Network Throughput Telemetry snapshots",
)
async def get_latest_onchain_activity(
    session: AsyncSession = Depends(get_session),
) -> OnchainActivityLatestResponse:
    now_utc = datetime.now(timezone.utc)
    dex_out = await _build_scope_latest(session, activity_scope="dex_aggregate", now_utc=now_utc)
    net_out = await _build_scope_latest(session, activity_scope="network", now_utc=now_utc)
    return OnchainActivityLatestResponse(
        as_of=now_utc,
        freshness_sla_minutes=ONCHAIN_FRESHNESS_SLA_MINUTES,
        dex_aggregate=dex_out,
        network=net_out,
    )


@router.get(
    "/history",
    response_model=PaginatedResponse[OnchainActivitySnapshotOut],
    summary="Bounded historical on-chain activity snapshots filtered by scope",
)
async def get_onchain_activity_history(
    scope: Literal["dex_aggregate", "network"] | None = Query(default=None),
    source_provider: str | None = Query(default=None),
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> PaginatedResponse[OnchainActivitySnapshotOut]:
    rows, total = await metrics_repo.list_onchain_activity_snapshots(
        session,
        activity_scope=scope,
        source_provider=source_provider,
        start=start,
        end=end,
        limit=limit,
        offset=offset,
    )
    return PaginatedResponse[OnchainActivitySnapshotOut](
        items=[OnchainActivitySnapshotOut.model_validate(r) for r in rows],
        pagination=PaginationMeta(
            limit=limit,
            offset=offset,
            total=total,
            has_more=(offset + len(rows)) < total,
        ),
    )
