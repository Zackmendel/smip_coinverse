"""V2.1 fair, bounded three-tier pool monitoring scheduler and capacity allocator.

Capacity allocation & borrowing policy:
- Total multi-pool snapshot capacity per cycle is bounded by
  `max_multi_pool_requests_per_cycle * MAX_MULTI_POOL_ADDRESSES` (30 pools/request).
- Pass 1 (Reserved): Tier 1, Tier 2, and Tier 3 each claim up to their configured
  `reserved_slots` from their overdue selectable pools so Tier 1 can never starve
  Tier 2 or Tier 3.
- Pass 2 (Fair borrowing): Any unused reserved capacity left over by tiers with
  fewer overdue pools than their reservation is redistributed round-robin across
  tiers that still have remaining overdue pools (1 -> 2 -> 3). Borrowing applies
  only to the current cycle and never reduces any tier's reservation in future cycles.
- Within every tier, selection is strictly deterministic and staleness-first:
  `(last_attempted_at ASC NULLS FIRST, last_observed_at ASC NULLS FIRST, id ASC)`,
  filtering out any pool currently under retry backoff (`next_retry_after > now_utc`).
- Deep-detail calls (`gt_get_pool_details`, 3 HTTP calls/pool) are bounded by
  `max_deep_details_per_cycle`, allocated strictly across Tier 1 and Tier 2
  (with reserved slots + borrowing), and NEVER allocated to Tier 3 probation pools.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

from backend.config import DatabaseSettings
from backend.ingestion.pool_lifecycle import is_pool_selectable_for_attempt
from backend.ingestion.timestamps import require_utc_datetime
from backend.models.registry import Pool
from backend.providers.onchain import MAX_MULTI_POOL_ADDRESSES

# Stable 64-bit PostgreSQL session advisory lock key shared across pool-mutating
# ingestion jobs (`pool_monitoring`, `pools`, `pool_details`) so conflicting pool
# writes cannot overlap while unrelated jobs (`market`, `news`, `supply`, `holders`)
# remain unblocked.
POOL_INGESTION_ADVISORY_LOCK_KEY: int = 0x534D4950_00020102
POOL_MONITOR_ADVISORY_LOCK_KEY: int = POOL_INGESTION_ADVISORY_LOCK_KEY

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True, slots=True)
class PoolMonitoringPolicy:
    """Configurable tier cadences, slot reservations, and per-cycle request budgets."""

    tier1_cadence_minutes: int = 15
    tier2_cadence_minutes: int = 30
    tier3_cadence_minutes: int = 60
    tier1_min_liquidity_usd: Decimal = Decimal("250000")
    tier1_min_volume_24h_usd: Decimal = Decimal("100000")
    max_multi_pool_requests_per_cycle: int = 6
    tier1_reserved_slots: int = 60
    tier2_reserved_slots: int = 90
    tier3_reserved_slots: int = 30
    max_deep_details_per_cycle: int = 3
    tier1_deep_detail_reserved: int = 2
    tier2_deep_detail_reserved: int = 1
    freshness_sla_minutes: int = 60

    @property
    def max_pools_per_cycle(self) -> int:
        return self.max_multi_pool_requests_per_cycle * MAX_MULTI_POOL_ADDRESSES

    def cadence_for_tier(self, tier: int) -> timedelta:
        if tier == 1:
            return timedelta(minutes=self.tier1_cadence_minutes)
        if tier == 2:
            return timedelta(minutes=self.tier2_cadence_minutes)
        return timedelta(minutes=self.tier3_cadence_minutes)

    def reserved_slots_for_tier(self, tier: int) -> int:
        if tier == 1:
            return self.tier1_reserved_slots
        if tier == 2:
            return self.tier2_reserved_slots
        return self.tier3_reserved_slots

    @classmethod
    def from_settings(cls, settings: DatabaseSettings) -> "PoolMonitoringPolicy":
        return cls(
            tier1_cadence_minutes=settings.pool_monitor_tier1_cadence_minutes,
            tier2_cadence_minutes=settings.pool_monitor_tier2_cadence_minutes,
            tier3_cadence_minutes=settings.pool_monitor_tier3_cadence_minutes,
            tier1_min_liquidity_usd=settings.pool_monitor_tier1_min_liquidity_usd,
            tier1_min_volume_24h_usd=settings.pool_monitor_tier1_min_volume_24h_usd,
            max_multi_pool_requests_per_cycle=settings.pool_monitor_max_multi_pool_requests_per_cycle,
            tier1_reserved_slots=settings.pool_monitor_tier1_reserved_slots,
            tier2_reserved_slots=settings.pool_monitor_tier2_reserved_slots,
            tier3_reserved_slots=settings.pool_monitor_tier3_reserved_slots,
            max_deep_details_per_cycle=settings.pool_monitor_max_deep_details_per_cycle,
            tier1_deep_detail_reserved=settings.pool_monitor_tier1_deep_detail_reserved,
            tier2_deep_detail_reserved=settings.pool_monitor_tier2_deep_detail_reserved,
            freshness_sla_minutes=settings.pool_monitor_freshness_sla_minutes,
        )


@dataclass(frozen=True, slots=True)
class TierSelectionPlan:
    """Deterministic selection plan for a single bounded monitoring cycle."""

    tier1_pools: tuple[Pool, ...]
    tier2_pools: tuple[Pool, ...]
    tier3_pools: tuple[Pool, ...]
    multi_pool_batches: tuple[tuple[Pool, ...], ...]
    deep_detail_pools: tuple[Pool, ...]
    reserved_allocated_by_tier: tuple[tuple[int, int], ...]
    borrowed_allocated_by_tier: tuple[tuple[int, int], ...]
    skipped_backoff_count: int
    skipped_not_due_count: int

    @property
    def total_selected(self) -> int:
        return len(self.tier1_pools) + len(self.tier2_pools) + len(self.tier3_pools)


def effective_monitoring_tier(pool: Pool) -> int | None:
    """Resolve the operational tier (1, 2, or 3) for a selectable pool."""
    if pool.monitoring_status == "probation":
        return 3
    if pool.monitoring_status in ("eligible", "monitored"):
        if pool.monitoring_tier in (1, 2):
            return pool.monitoring_tier
        return 1 if pool.discovery_source == "watchlist_seed" else 2
    return None


def evaluate_tier_assignment(
    pool: Pool,
    *,
    liquidity_usd: Decimal | None,
    volume_24h_usd: Decimal | None,
    policy: PoolMonitoringPolicy,
) -> int | None:
    """Determine the appropriate monitoring tier for an active pool after observation.

    - Watchlist/core pools (`discovery_source == 'watchlist_seed'`) remain Tier 1.
    - Probation pools remain Tier 3.
    - Eligible/monitored pools meeting Tier 1 liquidity and volume thresholds
      qualify for Tier 1; others remain Tier 2.
    """
    if pool.monitoring_status == "probation":
        return 3
    if pool.monitoring_status not in ("eligible", "monitored"):
        return None
    if pool.discovery_source == "watchlist_seed":
        return 1
    if (
        liquidity_usd is not None
        and volume_24h_usd is not None
        and liquidity_usd >= policy.tier1_min_liquidity_usd
        and volume_24h_usd >= policy.tier1_min_volume_24h_usd
    ):
        return 1
    return 2


def is_pool_due_for_observation(
    pool: Pool,
    *,
    tier: int,
    now_utc: datetime,
    policy: PoolMonitoringPolicy,
) -> bool:
    """Return True if a pool is due for observation under its tier cadence."""
    now = require_utc_datetime(now_utc, field_name="now_utc")
    if pool.last_observed_at is None:
        return True
    cadence = policy.cadence_for_tier(tier)
    return (now - pool.last_observed_at) >= cadence


def _staleness_sort_key(pool: Pool) -> tuple[bool, datetime, bool, datetime, str]:
    """Deterministic staleness-first sort key.

    Prioritizes never-attempted pools first, then oldest `last_attempted_at`,
    then oldest `last_observed_at`, with stable UUID string tie-breaking.
    """
    return (
        pool.last_attempted_at is not None,
        pool.last_attempted_at or _EPOCH_UTC,
        pool.last_observed_at is not None,
        pool.last_observed_at or _EPOCH_UTC,
        str(pool.id),
    )


def _deep_detail_sort_key(pool: Pool) -> tuple[bool, datetime, str]:
    """Deterministic staleness-first sort key for deep-detail rotation.

    Uses `last_deep_detail_attempted_at` exclusively so ordinary batched multi-pool
    observations (`last_attempted_at` / `last_observed_at`) never reset or starve
    deep-detail rotation among eligible Tier 1 and Tier 2 pools.
    """
    return (
        pool.last_deep_detail_attempted_at is not None,
        pool.last_deep_detail_attempted_at or _EPOCH_UTC,
        str(pool.id),
    )


def plan_monitoring_cycle(
    candidates: Sequence[Pool],
    *,
    now_utc: datetime,
    policy: PoolMonitoringPolicy,
) -> TierSelectionPlan:
    """Select pools fairly across Tiers 1, 2, and 3 within configured request budgets.

    Guarantees:
    - Pools under active retry backoff (`next_retry_after > now_utc`) yield capacity.
    - Each tier gets its reserved slots before unused capacity is borrowed.
    - Unused reserved slots are borrowed round-robin across tiers with remaining due pools.
    - Batches never exceed `MAX_MULTI_POOL_ADDRESSES` (30).
    - Deep-detail selection covers Tier 1 and Tier 2 only (never Tier 3) with zero duplicates.
    """
    now = require_utc_datetime(now_utc, field_name="now_utc")

    due_by_tier: dict[int, list[Pool]] = {1: [], 2: [], 3: []}
    skipped_backoff = 0
    skipped_not_due = 0

    for pool in candidates:
        tier = effective_monitoring_tier(pool)
        if tier is None:
            continue
        if not is_pool_selectable_for_attempt(pool, now_utc=now):
            if pool.next_retry_after is not None and pool.next_retry_after > now:
                skipped_backoff += 1
            continue
        if not is_pool_due_for_observation(pool, tier=tier, now_utc=now, policy=policy):
            skipped_not_due += 1
            continue
        due_by_tier[tier].append(pool)

    for tier in (1, 2, 3):
        due_by_tier[tier].sort(key=_staleness_sort_key)

    total_budget = policy.max_pools_per_cycle
    selected_by_tier: dict[int, list[Pool]] = {1: [], 2: [], 3: []}
    reserved_allocated: dict[int, int] = {1: 0, 2: 0, 3: 0}
    borrowed_allocated: dict[int, int] = {1: 0, 2: 0, 3: 0}

    # Pass 1: Allocate each tier's reserved capacity (bounded by total_budget).
    # Scale reservations proportionally only if sum of reservations exceeds total_budget.
    remaining_budget = total_budget
    for tier in (1, 2, 3):
        if remaining_budget <= 0:
            break
        take = min(policy.reserved_slots_for_tier(tier), remaining_budget, len(due_by_tier[tier]))
        if take > 0:
            selected_by_tier[tier].extend(due_by_tier[tier][:take])
            reserved_allocated[tier] = take
            remaining_budget -= take

    # Pass 2: Borrow unused reserved capacity fairly round-robin across tiers with overflow.
    cursor = {tier: len(selected_by_tier[tier]) for tier in (1, 2, 3)}
    while remaining_budget > 0:
        progressed = False
        for tier in (1, 2, 3):
            if remaining_budget <= 0:
                break
            idx = cursor[tier]
            if idx < len(due_by_tier[tier]):
                selected_by_tier[tier].append(due_by_tier[tier][idx])
                cursor[tier] = idx + 1
                borrowed_allocated[tier] += 1
                remaining_budget -= 1
                progressed = True
        if not progressed:
            break

    # Chunk all selected pools into multi-pool batches of <= 30 addresses.
    all_selected: list[Pool] = [
        *selected_by_tier[1],
        *selected_by_tier[2],
        *selected_by_tier[3],
    ]
    batches: list[tuple[Pool, ...]] = [
        tuple(all_selected[i : i + MAX_MULTI_POOL_ADDRESSES])
        for i in range(0, len(all_selected), MAX_MULTI_POOL_ADDRESSES)
    ]

    # Deep-detail selection: strictly Tier 1 and Tier 2 (never Tier 3 probation),
    # sorted by independent `last_deep_detail_attempted_at` so batched multi-pool
    # observations never reset deep-detail rotation or starve peers.
    deep_detail_selected: list[Pool] = []
    seen_deep_ids: set[uuid.UUID] = set()
    deep_budget = policy.max_deep_details_per_cycle

    if deep_budget > 0:
        t1_candidates = sorted(selected_by_tier[1], key=_deep_detail_sort_key)
        t2_candidates = sorted(selected_by_tier[2], key=_deep_detail_sort_key)

        # Reserved deep-detail allocation for Tier 1 then Tier 2.
        t1_take = min(policy.tier1_deep_detail_reserved, deep_budget, len(t1_candidates))
        for p in t1_candidates[:t1_take]:
            if p.id not in seen_deep_ids:
                deep_detail_selected.append(p)
                seen_deep_ids.add(p.id)

        rem_deep = deep_budget - len(deep_detail_selected)
        t2_take = min(policy.tier2_deep_detail_reserved, rem_deep, len(t2_candidates))
        for p in t2_candidates[:t2_take]:
            if p.id not in seen_deep_ids:
                deep_detail_selected.append(p)
                seen_deep_ids.add(p.id)

        # Borrow any unused deep-detail slots from Tier 1 then Tier 2.
        rem_deep = deep_budget - len(deep_detail_selected)
        if rem_deep > 0:
            for pool in (*t1_candidates[t1_take:], *t2_candidates[t2_take:]):
                if rem_deep <= 0:
                    break
                if pool.id not in seen_deep_ids:
                    deep_detail_selected.append(pool)
                    seen_deep_ids.add(pool.id)
                    rem_deep -= 1

    return TierSelectionPlan(
        tier1_pools=tuple(selected_by_tier[1]),
        tier2_pools=tuple(selected_by_tier[2]),
        tier3_pools=tuple(selected_by_tier[3]),
        multi_pool_batches=tuple(batches),
        deep_detail_pools=tuple(deep_detail_selected),
        reserved_allocated_by_tier=tuple((t, reserved_allocated[t]) for t in (1, 2, 3)),
        borrowed_allocated_by_tier=tuple((t, borrowed_allocated[t]) for t in (1, 2, 3)),
        skipped_backoff_count=skipped_backoff,
        skipped_not_due_count=skipped_not_due,
    )
