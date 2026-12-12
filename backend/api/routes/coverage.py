"""Read-only pool discovery and monitoring coverage endpoint."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session
from backend.api.schemas import (
    PoolConfiguredLimitsOut,
    PoolCoverageResponse,
    PoolDiscoveryCoverageOut,
    PoolFreshnessAndHealthOut,
    PoolLifecycleCountsOut,
    PoolTierCountsOut,
)
from backend.config import DatabaseSettings, get_database_settings
from backend.repositories.coverage import collect_pool_coverage

router = APIRouter(prefix="/api/v1/coverage", tags=["coverage"])


def _get_app_settings(request: Request) -> DatabaseSettings:
    cfg = getattr(request.app.state, "settings", None)
    return cfg if isinstance(cfg, DatabaseSettings) else get_database_settings()


@router.get(
    "/pools",
    response_model=PoolCoverageResponse,
    summary="Bounded Solana pool discovery, lifecycle, tier, and freshness coverage metrics",
)
async def get_pool_coverage_endpoint(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> PoolCoverageResponse:
    cfg = _get_app_settings(request)
    snap = await collect_pool_coverage(session, settings=cfg)
    return PoolCoverageResponse(
        as_of=snap.as_of,
        lifecycle=PoolLifecycleCountsOut(
            total_pools=snap.lifecycle.total_pools,
            discovered=snap.lifecycle.discovered,
            probation=snap.lifecycle.probation,
            eligible=snap.lifecycle.eligible,
            monitored=snap.lifecycle.monitored,
            inactive=snap.lifecycle.inactive,
            excluded=snap.lifecycle.excluded,
        ),
        tiers=PoolTierCountsOut(
            tier_1=snap.tiers.tier_1,
            tier_2=snap.tiers.tier_2,
            tier_3=snap.tiers.tier_3,
            unassigned=snap.tiers.unassigned,
        ),
        discovery=PoolDiscoveryCoverageOut(
            by_source=snap.discovery.by_source,
            associated_assets_count=snap.discovery.associated_assets_count,
            watchlist_assets_count=snap.discovery.watchlist_assets_count,
            watchlist_pools_count=snap.discovery.watchlist_pools_count,
            non_watchlist_discovered_pools_count=snap.discovery.non_watchlist_discovered_pools_count,
        ),
        freshness_and_health=PoolFreshnessAndHealthOut(
            freshness_tolerance_multiplier=snap.freshness_and_health.freshness_tolerance_multiplier,
            tier_sla_minutes=snap.freshness_and_health.tier_sla_minutes,
            operational_pools_count=snap.freshness_and_health.operational_pools_count,
            operational_statuses=list(snap.freshness_and_health.operational_statuses),
            excluded_from_freshness_statuses=list(
                snap.freshness_and_health.excluded_from_freshness_statuses
            ),
            observed_within_sla=snap.freshness_and_health.observed_within_sla,
            stale_pools=snap.freshness_and_health.stale_pools,
            never_observed_pools=snap.freshness_and_health.never_observed_pools,
            under_retry_backoff=snap.freshness_and_health.under_retry_backoff,
            with_consecutive_failures=snap.freshness_and_health.with_consecutive_failures,
            latest_observation_at=snap.freshness_and_health.latest_observation_at,
            latest_discovery_at=snap.freshness_and_health.latest_discovery_at,
            multi_pool_requests_last_1h=snap.freshness_and_health.multi_pool_requests_last_1h,
            pool_details_bundles_last_1h=snap.freshness_and_health.pool_details_bundles_last_1h,
        ),
        configured_limits=PoolConfiguredLimitsOut(
            discovery_sources=list(snap.configured_limits.discovery_sources),
            discovery_max_pages=snap.configured_limits.discovery_max_pages,
            discovery_max_results=snap.configured_limits.discovery_max_results,
            probation_max_pools=snap.configured_limits.probation_max_pools,
            max_multi_pool_requests_per_cycle=snap.configured_limits.max_multi_pool_requests_per_cycle,
            max_deep_details_per_cycle=snap.configured_limits.max_deep_details_per_cycle,
            tier1_reserved_slots=snap.configured_limits.tier1_reserved_slots,
            tier2_reserved_slots=snap.configured_limits.tier2_reserved_slots,
            tier3_reserved_slots=snap.configured_limits.tier3_reserved_slots,
            tier1_cadence_minutes=snap.configured_limits.tier1_cadence_minutes,
            tier2_cadence_minutes=snap.configured_limits.tier2_cadence_minutes,
            tier3_cadence_minutes=snap.configured_limits.tier3_cadence_minutes,
        ),
        is_exhaustive=snap.is_exhaustive,
        coverage_note=snap.coverage_note,
    )
