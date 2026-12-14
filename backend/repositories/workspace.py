"""Owner-scoped repositories for V2.6 subscriber watchlists, personal feed, alert rules, and alerts.

Strict security & audit invariants:
- Every query and mutation requires an explicit `owner_user_id: uuid.UUID`.
- Cross-tenant resource lookups/mutations raise `WorkspaceNotFoundError` (HTTP 404)
  identically to nonexistent IDs, preventing existence probing.
- Watchlist mutations NEVER modify `assets.is_watchlist`, `pools.monitoring_tier`,
  or global ingestion priority.
- `user_alert_deliveries` and `user_alert_acknowledgements` are strictly append-only;
  acknowledgement appends to `user_alert_acknowledgements` via `ON CONFLICT DO NOTHING`
  and never mutates `user_alert_deliveries`.
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal
import uuid

from sqlalchemy import delete, desc, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.intelligence import IntelligenceEvent
from backend.models.registry import Asset, Pool
from backend.models.workspace import (
    UserAlertAcknowledgement,
    UserAlertDelivery,
    UserAlertRule,
    UserWatchlist,
)
from backend.repositories.users import get_owned_record

SUPPORTED_INTELLIGENCE_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "aggregated_price_move_1h",
        "aggregated_price_move_24h",
        "aggregated_price_move_7d",
        "aggregated_volatility_spike",
        "price_dislocation",
        "pool_volume_spike",
        "pool_snapshot_volume_spike",
        "liquidity_shift",
        "orderflow_imbalance",
        "anomalous_trade",
        "wallet_owner_concentration",
        "unclassified_holder_concentration",
        "emerging_pool_activity",
        "tracked_pool_price_divergence",
        "tracked_pool_liquidity_comparison",
        "token_multi_pool_activity",
    }
)

SEVERITY_RANK: dict[str, int] = {
    "info": 1,
    "warning": 2,
    "critical": 3,
}


class WorkspaceNotFoundError(LookupError):
    """Raised when a workspace resource does not exist or belongs to another subscriber."""


class WorkspaceConflictError(ValueError):
    """Raised on duplicate watchlist entry or constraint conflict."""


class WorkspaceValidationError(ValueError):
    """Raised on invalid target, event type, severity, or threshold input."""


def _validate_event_types(event_types: list[str]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in event_types:
        cleaned = raw.strip().lower()
        if cleaned not in SUPPORTED_INTELLIGENCE_EVENT_TYPES:
            raise WorkspaceValidationError(
                f"Unsupported intelligence event_type {raw!r}. "
                f"Supported: {sorted(SUPPORTED_INTELLIGENCE_EVENT_TYPES)}"
            )
        if cleaned not in seen:
            seen.add(cleaned)
            normalized.append(cleaned)
    return normalized


def _validate_severity(min_severity: str) -> str:
    cleaned = min_severity.strip().lower()
    if cleaned not in SEVERITY_RANK:
        raise WorkspaceValidationError(
            f"Unsupported min_severity {min_severity!r}; expected 'info', 'warning', or 'critical'."
        )
    return cleaned


def _validate_significance(score: Decimal | None) -> Decimal | None:
    if score is None:
        return None
    if isinstance(score, bool) or not isinstance(score, Decimal):
        raise WorkspaceValidationError("min_significance_score must be a Decimal.")
    if not score.is_finite() or score < Decimal("0") or score > Decimal("100"):
        raise WorkspaceValidationError("min_significance_score must be between 0 and 100.")
    return score


async def _ensure_asset_exists(session: AsyncSession, asset_id: uuid.UUID) -> Asset:
    asset = (await session.execute(select(Asset).where(Asset.id == asset_id))).scalar_one_or_none()
    if asset is None:
        raise WorkspaceNotFoundError("Referenced asset not found.")
    return asset


async def _ensure_pool_exists(session: AsyncSession, pool_id: uuid.UUID) -> Pool:
    pool = (await session.execute(select(Pool).where(Pool.id == pool_id))).scalar_one_or_none()
    if pool is None:
        raise WorkspaceNotFoundError("Referenced pool not found.")
    return pool


# ---------------------------------------------------------------------------
# Personal Watchlists
# ---------------------------------------------------------------------------


async def add_watchlist_item(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    asset_id: uuid.UUID | None = None,
    pool_id: uuid.UUID | None = None,
    notes: str | None = None,
) -> UserWatchlist:
    """Add an existing asset or pool to the subscriber's personal watchlist."""
    if (asset_id is None) == (pool_id is None):
        raise WorkspaceValidationError("Provide exactly one of asset_id or pool_id.")

    if asset_id is not None:
        await _ensure_asset_exists(session, asset_id)
    if pool_id is not None:
        await _ensure_pool_exists(session, pool_id)

    clean_notes = notes.strip() if isinstance(notes, str) and notes.strip() else None
    item = UserWatchlist(
        user_id=owner_user_id,
        asset_id=asset_id,
        pool_id=pool_id,
        notes=clean_notes,
    )
    session.add(item)
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError as exc:
        raise WorkspaceConflictError("Target is already on your watchlist.") from exc
    return item


async def list_watchlist_items(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Return paginated watchlist entries owned by `owner_user_id` with target metadata."""
    bounded_limit = max(1, min(limit, 500))
    bounded_offset = max(0, offset)

    total = int(
        (
            await session.execute(
                select(func.count())
                .select_from(UserWatchlist)
                .where(UserWatchlist.user_id == owner_user_id)
            )
        ).scalar_one()
    )
    rows = (
        await session.execute(
            select(UserWatchlist, Asset, Pool)
            .outerjoin(Asset, Asset.id == UserWatchlist.asset_id)
            .outerjoin(Pool, Pool.id == UserWatchlist.pool_id)
            .where(UserWatchlist.user_id == owner_user_id)
            .order_by(desc(UserWatchlist.created_at), UserWatchlist.id)
            .limit(bounded_limit)
            .offset(bounded_offset)
        )
    ).all()

    items: list[dict[str, Any]] = []
    for wl, asset, pool in rows:
        items.append(
            {
                "id": wl.id,
                "target_type": "asset" if wl.asset_id is not None else "pool",
                "asset_id": wl.asset_id,
                "pool_id": wl.pool_id,
                "asset_symbol": asset.symbol if asset else None,
                "asset_name": asset.name if asset else None,
                "asset_mint_address": asset.mint_address if asset else None,
                "pool_name": pool.name if pool else None,
                "pool_address": pool.pool_address if pool else None,
                "pool_monitoring_status": pool.monitoring_status if pool else None,
                "notes": wl.notes,
                "created_at": wl.created_at,
            }
        )
    return items, total


async def remove_watchlist_item(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    watchlist_id: uuid.UUID,
) -> None:
    """Remove a watchlist entry strictly owned by `owner_user_id`."""
    res = await session.execute(
        delete(UserWatchlist).where(
            UserWatchlist.id == watchlist_id,
            UserWatchlist.user_id == owner_user_id,
        )
    )
    if (res.rowcount or 0) == 0:
        raise WorkspaceNotFoundError("Watchlist entry not found.")
    await session.flush()


# ---------------------------------------------------------------------------
# Personal Intelligence Feed
# ---------------------------------------------------------------------------


async def list_personal_intelligence_feed(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    min_severity: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[IntelligenceEvent], int, int]:
    """Select deduplicated persisted intelligence events matching the subscriber's watchlist."""
    bounded_limit = max(1, min(limit, 200))
    bounded_offset = max(0, offset)

    wl_rows = (
        await session.execute(
            select(UserWatchlist.asset_id, UserWatchlist.pool_id).where(
                UserWatchlist.user_id == owner_user_id
            )
        )
    ).all()
    watched_assets = {r.asset_id for r in wl_rows if r.asset_id is not None}
    watched_pools = {r.pool_id for r in wl_rows if r.pool_id is not None}
    watched_count = len(watched_assets) + len(watched_pools)

    if watched_count == 0:
        return [], 0, 0

    predicates = []
    if watched_assets:
        predicates.append(IntelligenceEvent.asset_id.in_(watched_assets))
    if watched_pools:
        predicates.append(IntelligenceEvent.pool_id.in_(watched_pools))

    base = select(IntelligenceEvent).where(or_(*predicates))
    if min_severity is not None:
        clean_sev = _validate_severity(min_severity)
        allowed_sevs = [sev for sev, rank in SEVERITY_RANK.items() if rank >= SEVERITY_RANK[clean_sev]]
        base = base.where(IntelligenceEvent.severity.in_(allowed_sevs))

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    events = list(
        (
            await session.execute(
                base.order_by(desc(IntelligenceEvent.detected_at), desc(IntelligenceEvent.id))
                .limit(bounded_limit)
                .offset(bounded_offset)
            )
        )
        .scalars()
        .all()
    )
    return events, total, watched_count


# ---------------------------------------------------------------------------
# Personal Alert Rules
# ---------------------------------------------------------------------------


async def create_alert_rule(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    asset_id: uuid.UUID | None = None,
    pool_id: uuid.UUID | None = None,
    event_types: list[str] | None = None,
    min_severity: str = "warning",
    min_significance_score: Decimal | None = None,
    is_enabled: bool = True,
) -> UserAlertRule:
    """Create a subscriber-owned alert rule with validated target, event types, and thresholds."""
    if asset_id is not None and pool_id is not None:
        raise WorkspaceValidationError("Alert rule cannot target both an asset and a pool.")
    if asset_id is not None:
        await _ensure_asset_exists(session, asset_id)
    if pool_id is not None:
        await _ensure_pool_exists(session, pool_id)

    clean_types = _validate_event_types(event_types or [])
    clean_sev = _validate_severity(min_severity)
    clean_sig = _validate_significance(min_significance_score)

    rule = UserAlertRule(
        user_id=owner_user_id,
        asset_id=asset_id,
        pool_id=pool_id,
        event_types=clean_types,
        min_severity=clean_sev,
        min_significance_score=clean_sig,
        is_enabled=is_enabled,
    )
    session.add(rule)
    await session.flush()
    return rule


async def list_alert_rules(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    enabled_only: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[UserAlertRule], int]:
    bounded_limit = max(1, min(limit, 500))
    bounded_offset = max(0, offset)

    base = select(UserAlertRule).where(UserAlertRule.user_id == owner_user_id)
    if enabled_only:
        base = base.where(UserAlertRule.is_enabled.is_(True))

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    rows = list(
        (
            await session.execute(
                base.order_by(desc(UserAlertRule.created_at), UserAlertRule.id)
                .limit(bounded_limit)
                .offset(bounded_offset)
            )
        )
        .scalars()
        .all()
    )
    return rows, total


async def update_alert_rule(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    rule_id: uuid.UUID,
    event_types: list[str] | None = None,
    min_severity: str | None = None,
    min_significance_score: Decimal | None = None,
    update_min_significance_score: bool = False,
    is_enabled: bool | None = None,
) -> UserAlertRule:
    """Update permitted fields on an owner-scoped alert rule."""
    rule = await get_owned_record(
        session, UserAlertRule, record_id=rule_id, owner_user_id=owner_user_id
    )
    if rule is None:
        raise WorkspaceNotFoundError("Alert rule not found.")

    if event_types is not None:
        rule.event_types = _validate_event_types(event_types)
    if min_severity is not None:
        rule.min_severity = _validate_severity(min_severity)
    if update_min_significance_score:
        rule.min_significance_score = _validate_significance(min_significance_score)
    if is_enabled is not None:
        rule.is_enabled = is_enabled

    rule.updated_at = datetime.now(timezone.utc)
    await session.flush()
    return rule


async def delete_or_disable_alert_rule(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    rule_id: uuid.UUID,
) -> Literal["deleted", "disabled"]:
    """Hard-delete an alert rule if it has zero historical deliveries; otherwise soft-disable it."""
    rule = await get_owned_record(
        session, UserAlertRule, record_id=rule_id, owner_user_id=owner_user_id
    )
    if rule is None:
        raise WorkspaceNotFoundError("Alert rule not found.")

    delivery_exists = (
        await session.execute(
            select(UserAlertDelivery.id)
            .where(
                UserAlertDelivery.rule_id == rule.id,
                UserAlertDelivery.user_id == owner_user_id,
            )
            .limit(1)
        )
    ).scalar_one_or_none()

    if delivery_exists is not None:
        rule.is_enabled = False
        rule.updated_at = datetime.now(timezone.utc)
        await session.flush()
        return "disabled"

    await session.delete(rule)
    await session.flush()
    return "deleted"


# ---------------------------------------------------------------------------
# Alert Deliveries & Append-Only Acknowledgements
# ---------------------------------------------------------------------------


async def list_alert_deliveries(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    unacknowledged_only: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """List immutable alert deliveries owned by `owner_user_id` with acknowledgement status."""
    bounded_limit = max(1, min(limit, 200))
    bounded_offset = max(0, offset)

    base = (
        select(UserAlertDelivery, UserAlertAcknowledgement, IntelligenceEvent)
        .outerjoin(
            UserAlertAcknowledgement,
            (UserAlertAcknowledgement.delivery_id == UserAlertDelivery.id)
            & (UserAlertAcknowledgement.user_id == owner_user_id),
        )
        .join(IntelligenceEvent, IntelligenceEvent.id == UserAlertDelivery.intelligence_event_id)
        .where(UserAlertDelivery.user_id == owner_user_id)
    )
    if unacknowledged_only:
        base = base.where(UserAlertAcknowledgement.id.is_(None))

    count_stmt = select(func.count()).select_from(base.subquery())
    total = int((await session.execute(count_stmt)).scalar_one())

    rows = (
        await session.execute(
            base.order_by(desc(UserAlertDelivery.triggered_at), desc(UserAlertDelivery.id))
            .limit(bounded_limit)
            .offset(bounded_offset)
        )
    ).all()

    items: list[dict[str, Any]] = []
    for deliv, ack, ev in rows:
        items.append(
            {
                "id": deliv.id,
                "rule_id": deliv.rule_id,
                "intelligence_event_id": deliv.intelligence_event_id,
                "event_type": ev.event_type,
                "severity": ev.severity,
                "significance_tier": ev.significance_tier,
                "significance_score": ev.significance_score,
                "title": ev.title,
                "summary": ev.summary,
                "detected_at": ev.detected_at,
                "triggered_at": deliv.triggered_at,
                "acknowledged": ack is not None,
                "acknowledged_at": ack.acknowledged_at if ack is not None else None,
                "matched_snapshot": deliv.matched_snapshot,
            }
        )
    return items, total


async def acknowledge_alert_delivery(
    session: AsyncSession,
    *,
    owner_user_id: uuid.UUID,
    delivery_id: int,
) -> tuple[UserAlertAcknowledgement, bool]:
    """Idempotently append an immutable acknowledgement for a subscriber-owned alert delivery."""
    delivery = await get_owned_record(
        session, UserAlertDelivery, record_id=delivery_id, owner_user_id=owner_user_id
    )
    if delivery is None:
        raise WorkspaceNotFoundError("Alert delivery not found.")

    stmt = (
        pg_insert(UserAlertAcknowledgement)
        .values(delivery_id=delivery.id, user_id=owner_user_id)
        .on_conflict_do_nothing(constraint="user_alert_acknowledgements_idempotency")
        .returning(UserAlertAcknowledgement)
    )
    inserted = (await session.execute(stmt)).scalar_one_or_none()
    if inserted is not None:
        return inserted, True

    existing = (
        await session.execute(
            select(UserAlertAcknowledgement).where(
                UserAlertAcknowledgement.delivery_id == delivery.id,
                UserAlertAcknowledgement.user_id == owner_user_id,
            )
        )
    ).scalar_one()
    return existing, False
