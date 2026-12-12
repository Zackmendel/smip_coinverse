"""Read-only PostgreSQL pool discovery and monitoring coverage service (V2.1).

Uses database-side SQLAlchemy aggregations and UTC timestamps. Never presents
unavailable timestamps as zero and never implies exhaustive Solana pool coverage.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import DatabaseSettings, get_database_settings
from backend.ingestion.pool_lifecycle import SELECTABLE_MONITORING_STATUSES
from backend.ingestion.timestamps import require_utc_datetime
from backend.models.provenance import RawApiResponse
from backend.models.registry import Asset, Pool, TokenPool


@dataclass(frozen=True, slots=True)
class PoolLifecycleCounts:
    total_pools: int
    discovered: int
    probation: int
    eligible: int
    monitored: int
    inactive: int
    excluded: int


@dataclass(frozen=True, slots=True)
class PoolTierCounts:
    tier_1: int
    tier_2: int
    tier_3: int
    unassigned: int


@dataclass(frozen=True, slots=True)
class PoolDiscoveryCoverage:
    by_source: dict[str, int]
    associated_assets_count: int
    watchlist_assets_count: int
    watchlist_pools_count: int
    non_watchlist_discovered_pools_count: int


@dataclass(frozen=True, slots=True)
class PoolFreshnessAndHealth:
    freshness_sla_minutes: int
    observed_within_sla: int
    stale_pools: int
    never_observed_pools: int
    under_retry_backoff: int
    with_consecutive_failures: int
    latest_observation_at: datetime | None
    latest_discovery_at: datetime | None
    multi_pool_requests_last_1h: int
    pool_details_bundles_last_1h: int


@dataclass(frozen=True, slots=True)
class PoolConfiguredLimits:
    discovery_sources: tuple[str, ...]
    discovery_max_pages: int
    discovery_max_results: int
    probation_max_pools: int
    max_multi_pool_requests_per_cycle: int
    max_deep_details_per_cycle: int
    tier1_reserved_slots: int
    tier2_reserved_slots: int
    tier3_reserved_slots: int
    tier1_cadence_minutes: int
    tier2_cadence_minutes: int
    tier3_cadence_minutes: int


@dataclass(frozen=True, slots=True)
class PoolCoverageSnapshot:
    as_of: datetime
    lifecycle: PoolLifecycleCounts
    tiers: PoolTierCounts
    discovery: PoolDiscoveryCoverage
    freshness_and_health: PoolFreshnessAndHealth
    configured_limits: PoolConfiguredLimits
    is_exhaustive: bool
    coverage_note: str


async def collect_pool_coverage(
    session: AsyncSession,
    *,
    now_utc: datetime | None = None,
    settings: DatabaseSettings | None = None,
) -> PoolCoverageSnapshot:
    """Compute actual pool discovery, lifecycle, tier, freshness, and health metrics from PostgreSQL."""
    cfg = settings or get_database_settings()
    now = require_utc_datetime(now_utc or datetime.now(timezone.utc), field_name="now_utc")
    sla_minutes = cfg.pool_monitor_freshness_sla_minutes
    sla_cutoff = now - timedelta(minutes=sla_minutes)
    cutoff_1h = now - timedelta(hours=1)

    # 1. Lifecycle counts via GROUP BY monitoring_status.
    status_rows = (
        await session.execute(
            select(Pool.monitoring_status, func.count(Pool.id)).group_by(Pool.monitoring_status)
        )
    ).all()
    status_map = {str(st): int(cnt) for st, cnt in status_rows}
    total_pools = sum(status_map.values())
    lifecycle = PoolLifecycleCounts(
        total_pools=total_pools,
        discovered=status_map.get("discovered", 0),
        probation=status_map.get("probation", 0),
        eligible=status_map.get("eligible", 0),
        monitored=status_map.get("monitored", 0),
        inactive=status_map.get("inactive", 0),
        excluded=status_map.get("excluded", 0),
    )

    # 2. Monitoring tier counts via GROUP BY monitoring_tier.
    tier_rows = (
        await session.execute(
            select(Pool.monitoring_tier, func.count(Pool.id)).group_by(Pool.monitoring_tier)
        )
    ).all()
    tier_map: dict[int | None, int] = {t: int(cnt) for t, cnt in tier_rows}
    tiers = PoolTierCounts(
        tier_1=tier_map.get(1, 0),
        tier_2=tier_map.get(2, 0),
        tier_3=tier_map.get(3, 0),
        unassigned=tier_map.get(None, 0),
    )

    # 3. Discovery provenance & asset coverage.
    source_rows = (
        await session.execute(
            select(Pool.discovery_source, func.count(Pool.id)).group_by(Pool.discovery_source)
        )
    ).all()
    by_source: dict[str, int] = {}
    for src, cnt in sorted(source_rows, key=lambda r: (r[0] is None, str(r[0] or ""))):
        key = str(src) if src else "unknown"
        by_source[key] = int(cnt)

    associated_assets_count = int(
        (
            await session.execute(
                select(func.count(func.distinct(TokenPool.asset_id)))
            )
        ).scalar_one()
    )
    watchlist_assets_count = int(
        (
            await session.execute(
                select(func.count(Asset.id)).where(Asset.is_watchlist.is_(True))
            )
        ).scalar_one()
    )
    watchlist_pools_count = by_source.get("watchlist_seed", 0)
    non_watchlist_discovered_pools_count = max(0, total_pools - watchlist_pools_count)

    discovery = PoolDiscoveryCoverage(
        by_source=by_source,
        associated_assets_count=associated_assets_count,
        watchlist_assets_count=watchlist_assets_count,
        watchlist_pools_count=watchlist_pools_count,
        non_watchlist_discovered_pools_count=non_watchlist_discovered_pools_count,
    )

    # 4. Freshness, backoff, and provider failure health (single aggregate query over pools).
    active_cond = Pool.monitoring_status.in_(tuple(SELECTABLE_MONITORING_STATUSES))
    health_row = (
        await session.execute(
            select(
                func.coalesce(
                    func.sum(
                        case(
                            (active_cond & Pool.last_observed_at.is_not(None) & (Pool.last_observed_at >= sla_cutoff), 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (active_cond & Pool.last_observed_at.is_not(None) & (Pool.last_observed_at < sla_cutoff), 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (active_cond & Pool.last_observed_at.is_(None), 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (Pool.next_retry_after.is_not(None) & (Pool.next_retry_after > now), 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.coalesce(
                    func.sum(
                        case(
                            (Pool.consecutive_failures > 0, 1),
                            else_=0,
                        )
                    ),
                    0,
                ),
                func.max(Pool.last_observed_at),
                func.max(Pool.discovered_at),
            )
        )
    ).one()

    # 5. Request utilization over last 1h from raw_api_responses.
    multi_req_1h = int(
        (
            await session.execute(
                select(func.count(RawApiResponse.id)).where(
                    RawApiResponse.source == "onchain",
                    RawApiResponse.fetched_at >= cutoff_1h,
                    RawApiResponse.endpoint.like("%/pools/multi/%"),
                )
            )
        ).scalar_one()
    )
    details_bundles_1h = int(
        (
            await session.execute(
                select(func.count(RawApiResponse.id)).where(
                    RawApiResponse.source == "onchain",
                    RawApiResponse.fetched_at >= cutoff_1h,
                    RawApiResponse.endpoint.like("%/ohlcv/%"),
                )
            )
        ).scalar_one()
    )

    freshness_and_health = PoolFreshnessAndHealth(
        freshness_sla_minutes=sla_minutes,
        observed_within_sla=int(health_row[0]),
        stale_pools=int(health_row[1]),
        never_observed_pools=int(health_row[2]),
        under_retry_backoff=int(health_row[3]),
        with_consecutive_failures=int(health_row[4]),
        latest_observation_at=health_row[5],
        latest_discovery_at=health_row[6],
        multi_pool_requests_last_1h=multi_req_1h,
        pool_details_bundles_last_1h=details_bundles_1h,
    )

    configured_limits = PoolConfiguredLimits(
        discovery_sources=tuple(cfg.pool_discovery_sources),
        discovery_max_pages=cfg.pool_discovery_max_pages,
        discovery_max_results=cfg.pool_discovery_max_results,
        probation_max_pools=cfg.pool_probation_max_pools,
        max_multi_pool_requests_per_cycle=cfg.pool_monitor_max_multi_pool_requests_per_cycle,
        max_deep_details_per_cycle=cfg.pool_monitor_max_deep_details_per_cycle,
        tier1_reserved_slots=cfg.pool_monitor_tier1_reserved_slots,
        tier2_reserved_slots=cfg.pool_monitor_tier2_reserved_slots,
        tier3_reserved_slots=cfg.pool_monitor_tier3_reserved_slots,
        tier1_cadence_minutes=cfg.pool_monitor_tier1_cadence_minutes,
        tier2_cadence_minutes=cfg.pool_monitor_tier2_cadence_minutes,
        tier3_cadence_minutes=cfg.pool_monitor_tier3_cadence_minutes,
    )

    sources_label = ", ".join(cfg.pool_discovery_sources) if cfg.pool_discovery_sources else "none"
    coverage_note = (
        f"Bounded Solana pool coverage derived from configured GeckoTerminal discovery sources "
        f"({sources_label}; max {cfg.pool_discovery_max_pages} pages, {cfg.pool_discovery_max_results} "
        f"results/run) plus watchlist seeds. Discovered pools are distinct from eligible and actively "
        f"monitored pools; these metrics do not represent exhaustive coverage of all Solana DEX pools."
    )

    return PoolCoverageSnapshot(
        as_of=now,
        lifecycle=lifecycle,
        tiers=tiers,
        discovery=discovery,
        freshness_and_health=freshness_and_health,
        configured_limits=configured_limits,
        is_exhaustive=False,
        coverage_note=coverage_note,
    )
