"""Deterministic subscriber alert matching stage for the existing SMIP pipeline (V2.6-C2).

Matches persisted `intelligence_events` against enabled `user_alert_rules` belonging to
active users (`users.is_active = true`) and appends immutable `user_alert_deliveries`
via PostgreSQL `ON CONFLICT (rule_id, intelligence_event_id) DO NOTHING`.

Strictly in-database: never sends Telegram messages, emails, or external webhooks,
never modifies global detector logic, and isolates errors from ingestion/detection status.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.ingestion.runner import sanitize_text
from backend.ingestion.timestamps import require_utc_datetime
from backend.models.intelligence import IntelligenceEvent
from backend.models.workspace import (
    User,
    UserAlertDelivery,
    UserAlertRule,
    UserWatchlist,
)
from backend.repositories.workspace import SEVERITY_RANK

DEFAULT_ALERT_MATCH_LOOKBACK = timedelta(hours=2)


@dataclass(frozen=True, slots=True)
class AlertMatchingSummary:
    rules_evaluated: int = 0
    events_inspected: int = 0
    deliveries_created: int = 0
    deliveries_deduplicated: int = 0
    errors: tuple[str, ...] = ()


def _rule_active_since(rule: UserAlertRule) -> datetime | None:
    """Return the UTC timestamp from which this rule is eligible to match new events.

    Using max(created_at, updated_at) ensures:
    - Newly created rules never retroactively replay historical events from the 2h lookback.
    - Re-enabled (or threshold-modified) rules never replay events detected while disabled.
    - Unmodified active rules retain their original activation boundary and delivery history.
    """
    timestamps = [ts for ts in (rule.created_at, rule.updated_at) if ts is not None]
    if not timestamps:
        return None
    return max(require_utc_datetime(ts, field_name="rule_timestamp") for ts in timestamps)


def event_matches_rule(
    *,
    event: IntelligenceEvent,
    rule: UserAlertRule,
    watched_assets: set[uuid.UUID],
    watched_pools: set[uuid.UUID],
) -> bool:
    """Deterministically evaluate whether a persisted IntelligenceEvent matches an enabled rule."""
    if not rule.is_enabled:
        return False

    # 0. Prevent historical replay: event must be detected at or after rule creation/re-activation.
    active_since = _rule_active_since(rule)
    if active_since is not None:
        event_detected = require_utc_datetime(event.detected_at, field_name="event.detected_at")
        if event_detected < active_since:
            return False

    # 1. Target scope match
    if rule.asset_id is not None:
        if event.asset_id != rule.asset_id:
            return False
    elif rule.pool_id is not None:
        if event.pool_id != rule.pool_id:
            return False
    else:
        # Global watchlist rule: event must relate to at least one watched asset or pool.
        asset_hit = event.asset_id is not None and event.asset_id in watched_assets
        pool_hit = event.pool_id is not None and event.pool_id in watched_pools
        if not (asset_hit or pool_hit):
            return False

    # 2. Event type filter (empty list matches any supported event type)
    allowed_types = rule.event_types if isinstance(rule.event_types, list) else []
    if allowed_types and event.event_type not in allowed_types:
        return False

    # 3. Minimum severity filter
    ev_rank = SEVERITY_RANK.get(event.severity, 0)
    min_rank = SEVERITY_RANK.get(rule.min_severity, SEVERITY_RANK["warning"])
    if ev_rank < min_rank:
        return False

    # 4. Minimum significance score filter (exact Decimal comparison)
    if rule.min_significance_score is not None:
        if event.significance_score is None:
            return False
        if Decimal(event.significance_score) < Decimal(rule.min_significance_score):
            return False

    return True


async def match_and_persist_alert_deliveries(
    session: AsyncSession,
    *,
    as_of: datetime,
    candidate_event_ids: Sequence[uuid.UUID] = (),
    lookback: timedelta = DEFAULT_ALERT_MATCH_LOOKBACK,
) -> AlertMatchingSummary:
    """Match candidate/recent persisted intelligence events against all active enabled rules."""
    as_of_utc = require_utc_datetime(as_of, field_name="as_of")
    cutoff = as_of_utc - lookback

    # 1. Load enabled rules strictly for active users.
    rules = list(
        (
            await session.execute(
                select(UserAlertRule)
                .join(User, User.id == UserAlertRule.user_id)
                .where(
                    User.is_active.is_(True),
                    UserAlertRule.is_enabled.is_(True),
                )
            )
        )
        .scalars()
        .all()
    )
    if not rules:
        return AlertMatchingSummary(rules_evaluated=0, events_inspected=0)

    # 2. Load candidate events (explicitly created IDs plus bounded lookback window).
    if candidate_event_ids:
        events = list(
            (
                await session.execute(
                    select(IntelligenceEvent).where(
                        (IntelligenceEvent.id.in_(list(candidate_event_ids)))
                        | (
                            (IntelligenceEvent.detected_at >= cutoff)
                            & (IntelligenceEvent.detected_at <= as_of_utc)
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
    else:
        events = list(
            (
                await session.execute(
                    select(IntelligenceEvent).where(
                        IntelligenceEvent.detected_at >= cutoff,
                        IntelligenceEvent.detected_at <= as_of_utc,
                    )
                )
            )
            .scalars()
            .all()
        )

    if not events:
        return AlertMatchingSummary(rules_evaluated=len(rules), events_inspected=0)

    # 3. Load watchlists only for users who have global-watchlist rules (asset_id IS NULL AND pool_id IS NULL).
    global_rule_user_ids = {
        r.user_id for r in rules if r.asset_id is None and r.pool_id is None
    }
    watched_assets_by_user: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    watched_pools_by_user: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    if global_rule_user_ids:
        wl_rows = (
            await session.execute(
                select(
                    UserWatchlist.user_id,
                    UserWatchlist.asset_id,
                    UserWatchlist.pool_id,
                ).where(UserWatchlist.user_id.in_(global_rule_user_ids))
            )
        ).all()
        for uid, aid, pid in wl_rows:
            if aid is not None:
                watched_assets_by_user[uid].add(aid)
            if pid is not None:
                watched_pools_by_user[uid].add(pid)

    # 4. Evaluate matches and append idempotently via ON CONFLICT DO NOTHING.
    matched_rows: list[dict[str, object]] = []
    for rule in rules:
        u_assets = watched_assets_by_user.get(rule.user_id, set())
        u_pools = watched_pools_by_user.get(rule.user_id, set())
        for ev in events:
            if event_matches_rule(
                event=ev,
                rule=rule,
                watched_assets=u_assets,
                watched_pools=u_pools,
            ):
                matched_rows.append(
                    {
                        "user_id": rule.user_id,
                        "rule_id": rule.id,
                        "intelligence_event_id": ev.id,
                        "matched_snapshot": {
                            "event_type": ev.event_type,
                            "severity": ev.severity,
                            "significance_tier": ev.significance_tier,
                            "significance_score": (
                                str(ev.significance_score)
                                if ev.significance_score is not None
                                else None
                            ),
                            "title": ev.title,
                            "rule_min_severity": rule.min_severity,
                            "rule_min_significance_score": (
                                str(rule.min_significance_score)
                                if rule.min_significance_score is not None
                                else None
                            ),
                        },
                        "triggered_at": as_of_utc,
                    }
                )

    if not matched_rows:
        return AlertMatchingSummary(
            rules_evaluated=len(rules),
            events_inspected=len(events),
            deliveries_created=0,
            deliveries_deduplicated=0,
        )

    stmt = (
        pg_insert(UserAlertDelivery)
        .values(matched_rows)
        .on_conflict_do_nothing(constraint="user_alert_deliveries_idempotency")
    )
    res = await session.execute(stmt)
    created = int(res.rowcount or 0)
    deduped = max(0, len(matched_rows) - created)

    return AlertMatchingSummary(
        rules_evaluated=len(rules),
        events_inspected=len(events),
        deliveries_created=created,
        deliveries_deduplicated=deduped,
    )


async def run_subscriber_alert_matching_stage(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    as_of: datetime,
    candidate_event_ids: Sequence[uuid.UUID] = (),
) -> AlertMatchingSummary:
    """Isolated pipeline stage that commits subscriber alert deliveries without affecting detection."""
    try:
        async with session_factory() as session:
            summary = await match_and_persist_alert_deliveries(
                session,
                as_of=as_of,
                candidate_event_ids=candidate_event_ids,
            )
            await session.commit()
            return summary
    except Exception as exc:
        return AlertMatchingSummary(
            errors=(sanitize_text(f"alert_matching: {type(exc).__name__}: {exc}"),)
        )
