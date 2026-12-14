"""Server-side assembly for SMIP V2.4 Research-First Editorial Homepage & section endpoints.

Strict architectural invariants:
- Frontend never assembles research from raw external providers; all sections are
  assembled deterministically from persisted PostgreSQL records.
- Only validated publicly published reports (`visibility='public'`,
  `publication_status='published'`, `validation_status='passed'`) are surfaced on
  public editorial endpoints.
- Every section returns a standardized readiness envelope (`available`, `empty`,
  `stale`, `unavailable`, `not_implemented`) and never fabricates placeholder metrics
  or synthetic values.
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ingestion.monitoring import DEFAULT_FRESHNESS_SLA_MINUTES
from backend.ingestion.normalizers.supply import WRAPPED_SOL_MINT
from backend.models.intelligence import AiReport, IntelligenceEvent
from backend.models.onchain import NewsItem
from backend.models.registry import Asset, Dex, Pool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.repositories import coverage as coverage_repo
from backend.repositories import metrics as metrics_repo
from backend.repositories import read as read_repo
from backend.repositories import reports as reports_repo

SectionStatus = Literal["available", "empty", "stale", "unavailable", "not_implemented"]

EDITORIAL_SECTION_NAMES: tuple[str, ...] = (
    "lead_daily_brief",
    "latest_research",
    "market_movers",
    "volume_anomalies",
    "liquidity_watch",
    "emerging_tokens",
    "ecosystem_news",
    "market_sentiment",
    "onchain_activity",
    "compact_market_snapshot",
)


def _age_minutes(now_utc: datetime, ts: datetime | None) -> float | None:
    if ts is None:
        return None
    return max(0.0, (now_utc - ts).total_seconds() / 60.0)


def _envelope(
    *,
    section_status: SectionStatus,
    data: Any,
    as_of: datetime | None = None,
    freshness_sla_minutes: int | None = None,
    status_reason: str | None = None,
    coverage_note: str | None = None,
) -> dict[str, Any]:
    return {
        "section_status": section_status,
        "data": data,
        "as_of": as_of,
        "freshness_sla_minutes": freshness_sla_minutes,
        "status_reason": status_reason,
        "coverage_note": coverage_note,
    }


def _report_card_dict(report: AiReport, *, related_reports: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rj = report.report_json if isinstance(report.report_json, dict) else {}
    return {
        "id": report.id,
        "slug": report.slug,
        "report_type": report.report_type,
        "scope_type": report.scope_type,
        "title": report.title,
        "executive_summary": rj.get("executive_summary"),
        "confidence": rj.get("confidence"),
        "report_freshness": rj.get("report_freshness"),
        "limitations": list(rj.get("limitations", [])) if isinstance(rj.get("limitations"), list) else [],
        "coverage_start_at": report.coverage_start_at,
        "coverage_end_at": report.coverage_end_at,
        "published_at": report.published_at,
        "generated_at": report.generated_at,
        "version": report.version,
        "related_reports": related_reports or [],
    }


async def _latest_public_report_by_type(
    session: AsyncSession,
    report_type: str,
) -> AiReport | None:
    stmt = (
        select(AiReport)
        .where(
            AiReport.visibility == "public",
            AiReport.publication_status == "published",
            AiReport.validation_status == "passed",
            AiReport.report_type == report_type,
            AiReport.slug.is_not(None),
            AiReport.published_at.is_not(None),
        )
        .order_by(desc(AiReport.published_at), desc(AiReport.id))
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def build_lead_daily_brief_section(
    session: AsyncSession,
    *,
    now_utc: datetime,
    coverage_note: str | None = None,
) -> dict[str, Any]:
    sla_minutes = 36 * 60  # Daily Brief expected at least every 36h before considered stale
    lead = await _latest_public_report_by_type(session, "daily_brief")
    if lead is None:
        return _envelope(
            section_status="empty",
            data=None,
            as_of=None,
            freshness_sla_minutes=sla_minutes,
            status_reason="No validated Solana Daily Brief has been published yet.",
            coverage_note=coverage_note,
        )

    relations = await reports_repo.list_report_relations(session, lead.id)
    related_reports = [
        {
            "report_id": r["related_report_id"],
            "slug": r["related_report_slug"],
            "title": r["related_report_title"],
            "report_type": r["related_report_type"],
        }
        for r in relations
        if r["relation_type"] == "synthesises_report" and r["related_report_slug"]
    ]

    age = _age_minutes(now_utc, lead.published_at)
    is_stale = age is not None and age > sla_minutes
    return _envelope(
        section_status="stale" if is_stale else "available",
        data=_report_card_dict(lead, related_reports=related_reports),
        as_of=lead.published_at,
        freshness_sla_minutes=sla_minutes,
        status_reason=(
            f"Latest Daily Brief is {age / 60.0:.1f}h old (exceeds 36h freshness window)."
            if is_stale and age is not None
            else None
        ),
        coverage_note=coverage_note,
    )


async def build_latest_research_section(
    session: AsyncSession,
    *,
    now_utc: datetime,
    exclude_report_id: Any = None,
    limit: int = 8,
    coverage_note: str | None = None,
) -> dict[str, Any]:
    sla_minutes = 12 * 60
    stmt = (
        select(AiReport)
        .where(
            AiReport.visibility == "public",
            AiReport.publication_status == "published",
            AiReport.validation_status == "passed",
            AiReport.slug.is_not(None),
            AiReport.published_at.is_not(None),
        )
        .order_by(desc(AiReport.published_at), desc(AiReport.id))
        .limit(limit + 1)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    if exclude_report_id is not None:
        rows = [r for r in rows if r.id != exclude_report_id]
    rows = rows[:limit]

    if not rows:
        return _envelope(
            section_status="empty",
            data=[],
            as_of=None,
            freshness_sla_minutes=sla_minutes,
            status_reason="No additional published research reports are available yet.",
            coverage_note=coverage_note,
        )

    newest_ts = rows[0].published_at
    age = _age_minutes(now_utc, newest_ts)
    is_stale = age is not None and age > sla_minutes
    return _envelope(
        section_status="stale" if is_stale else "available",
        data=[_report_card_dict(r) for r in rows],
        as_of=newest_ts,
        freshness_sla_minutes=sla_minutes,
        status_reason=(
            f"Most recent research publication is {age / 60.0:.1f}h old."
            if is_stale and age is not None
            else None
        ),
        coverage_note=coverage_note,
    )


async def build_market_movers_section(
    session: AsyncSession,
    *,
    now_utc: datetime,
    limit: int = 6,
    coverage_note: str | None = None,
) -> dict[str, Any]:
    sla_minutes = DEFAULT_FRESHNESS_SLA_MINUTES.get("token_market_snapshots", 60)
    latest_subq = (
        select(
            TokenMarketSnapshot.asset_id,
            func.max(TokenMarketSnapshot.observed_at).label("max_obs"),
        )
        .group_by(TokenMarketSnapshot.asset_id)
        .subquery()
    )
    rows = (
        await session.execute(
            select(Asset, TokenMarketSnapshot)
            .join(TokenMarketSnapshot, TokenMarketSnapshot.asset_id == Asset.id)
            .join(
                latest_subq,
                (TokenMarketSnapshot.asset_id == latest_subq.c.asset_id)
                & (TokenMarketSnapshot.observed_at == latest_subq.c.max_obs),
            )
            .where(Asset.is_active.is_(True))
            .order_by(desc(func.abs(TokenMarketSnapshot.price_change_24h_pct)).nulls_last())
            .limit(limit)
        )
    ).all()

    latest_report = await _latest_public_report_by_type(session, "market_movers")
    if not rows:
        return _envelope(
            section_status="empty",
            data=None,
            as_of=None,
            freshness_sla_minutes=sla_minutes,
            status_reason="No aggregated token market snapshots are available yet.",
            coverage_note=coverage_note,
        )

    newest_ts = max(snap.observed_at for _, snap in rows)
    age = _age_minutes(now_utc, newest_ts)
    is_stale = age is not None and age > sla_minutes

    movers = [
        {
            "asset_id": asset.id,
            "mint_address": asset.mint_address,
            "symbol": asset.symbol,
            "name": asset.name,
            "aggregated_price_usd": snap.aggregated_price_usd,
            "price_change_24h_pct": snap.price_change_24h_pct,
            "aggregated_volume_24h_usd": snap.aggregated_volume_24h_usd,
            "observed_at": snap.observed_at,
            "source": snap.source,
        }
        for asset, snap in rows
    ]
    return _envelope(
        section_status="stale" if is_stale else "available",
        data={
            "items": movers,
            "latest_report_slug": latest_report.slug if latest_report else None,
            "latest_report_title": latest_report.title if latest_report else None,
        },
        as_of=newest_ts,
        freshness_sla_minutes=sla_minutes,
        status_reason=(
            f"Aggregated token market snapshots are {age:.0f}m old (SLA {sla_minutes}m)."
            if is_stale and age is not None
            else None
        ),
        coverage_note=coverage_note,
    )


async def _build_event_driven_section(
    session: AsyncSession,
    *,
    now_utc: datetime,
    event_types: tuple[str, ...],
    report_type: str,
    empty_reason: str,
    limit: int = 5,
    coverage_note: str | None = None,
) -> dict[str, Any]:
    sla_minutes = 6 * 60
    events = list(
        (
            await session.execute(
                select(IntelligenceEvent)
                .where(IntelligenceEvent.event_type.in_(list(event_types)))
                .order_by(
                    desc(IntelligenceEvent.detected_at),
                    desc(IntelligenceEvent.significance_score).nulls_last(),
                )
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    latest_report = await _latest_public_report_by_type(session, report_type)

    if not events and latest_report is None:
        return _envelope(
            section_status="empty",
            data=None,
            as_of=None,
            freshness_sla_minutes=sla_minutes,
            status_reason=empty_reason,
            coverage_note=coverage_note,
        )

    timestamps = [ev.detected_at for ev in events]
    if latest_report and latest_report.published_at:
        timestamps.append(latest_report.published_at)
    newest_ts = max(timestamps) if timestamps else None
    age = _age_minutes(now_utc, newest_ts)
    is_stale = age is not None and age > sla_minutes

    event_items = [
        {
            "id": ev.id,
            "event_type": ev.event_type,
            "severity": ev.severity,
            "significance_tier": ev.significance_tier,
            "significance_score": ev.significance_score,
            "title": ev.title,
            "summary": ev.summary,
            "detected_at": ev.detected_at,
        }
        for ev in events
    ]
    return _envelope(
        section_status="stale" if is_stale else "available",
        data={
            "events": event_items,
            "latest_report_slug": latest_report.slug if latest_report else None,
            "latest_report_title": latest_report.title if latest_report else None,
        },
        as_of=newest_ts,
        freshness_sla_minutes=sla_minutes,
        status_reason=(
            f"Latest {report_type.replace('_', ' ')} signal is {age / 60.0:.1f}h old."
            if is_stale and age is not None
            else None
        ),
        coverage_note=coverage_note,
    )


async def build_emerging_tokens_section(
    session: AsyncSession,
    *,
    now_utc: datetime,
    limit: int = 5,
    coverage_note: str | None = None,
) -> dict[str, Any]:
    sla_minutes = 24 * 60
    pools_rows = (
        await session.execute(
            select(Pool, Dex)
            .outerjoin(Dex, Pool.dex_id == Dex.id)
            .where(
                Pool.monitoring_status.in_(("probation", "eligible", "monitored")),
                Pool.discovery_source != "watchlist_seed",
            )
            .order_by(desc(Pool.discovered_at), desc(Pool.id))
            .limit(limit)
        )
    ).all()
    latest_report = await _latest_public_report_by_type(session, "emerging_tokens")

    if not pools_rows and latest_report is None:
        return _envelope(
            section_status="empty",
            data=None,
            as_of=None,
            freshness_sla_minutes=sla_minutes,
            status_reason="No newly discovered non-watchlist eligible or probation pools yet.",
            coverage_note=coverage_note,
        )

    latest_snaps = await read_repo.get_latest_pool_snapshots(
        session, pool_ids=[p.id for p, _ in pools_rows]
    )
    items = []
    timestamps: list[datetime] = []
    for pool, dex in pools_rows:
        ps = latest_snaps.get(pool.id)
        obs_ts = ps.observed_at if ps else pool.discovered_at
        if obs_ts is not None:
            timestamps.append(obs_ts)
        items.append(
            {
                "pool_id": pool.id,
                "pool_address": pool.pool_address,
                "name": pool.name,
                "dex_name": dex.name if dex else None,
                "monitoring_status": pool.monitoring_status,
                "monitoring_tier": pool.monitoring_tier,
                "discovery_source": pool.discovery_source,
                "discovered_at": pool.discovered_at,
                "pool_liquidity_usd": ps.pool_liquidity_usd if ps else None,
                "pool_volume_24h_usd": ps.pool_volume_24h_usd if ps else None,
            }
        )
    if latest_report and latest_report.published_at:
        timestamps.append(latest_report.published_at)
    newest_ts = max(timestamps) if timestamps else None
    age = _age_minutes(now_utc, newest_ts)
    is_stale = age is not None and age > sla_minutes

    return _envelope(
        section_status="stale" if is_stale else "available",
        data={
            "pools": items,
            "latest_report_slug": latest_report.slug if latest_report else None,
            "latest_report_title": latest_report.title if latest_report else None,
        },
        as_of=newest_ts,
        freshness_sla_minutes=sla_minutes,
        status_reason=(
            f"Latest emerging pool observation is {age / 60.0:.1f}h old."
            if is_stale and age is not None
            else None
        ),
        coverage_note=coverage_note,
    )


async def build_ecosystem_news_section(
    session: AsyncSession,
    *,
    now_utc: datetime,
    limit: int = 8,
) -> dict[str, Any]:
    sla_minutes = DEFAULT_FRESHNESS_SLA_MINUTES.get("news_items", 180)
    rows, _ = await read_repo.list_news_items(session, limit=limit, offset=0)
    if not rows:
        return _envelope(
            section_status="empty",
            data=[],
            as_of=None,
            freshness_sla_minutes=sla_minutes,
            status_reason="No external ecosystem news articles have been ingested yet.",
            coverage_note="External news is attributed to third-party publishers and is distinct from SMIP research.",
        )

    newest_ts = max((r.published_at or r.ingested_at) for r in rows)
    age = _age_minutes(now_utc, newest_ts)
    is_stale = age is not None and age > sla_minutes

    items = [
        {
            "id": r.id,
            "url": r.url,
            "title": r.title,
            "source_name": r.source_name,
            "published_at": r.published_at,
            "source": r.source,
            "ingested_at": r.ingested_at,
        }
        for r in rows
    ]
    return _envelope(
        section_status="stale" if is_stale else "available",
        data=items,
        as_of=newest_ts,
        freshness_sla_minutes=sla_minutes,
        status_reason=(
            f"Latest external news item is {age / 60.0:.1f}h old (SLA {sla_minutes // 60}h)."
            if is_stale and age is not None
            else None
        ),
        coverage_note="External news is attributed to third-party publishers and is distinct from SMIP research.",
    )


V2_5_METRICS_SLA_MINUTES = 60


async def build_market_sentiment_section(
    session: AsyncSession,
    *,
    now_utc: datetime,
) -> dict[str, Any]:
    """Assemble the live V2.5 Market Sentiment editorial section from persisted snapshots."""
    snap = await metrics_repo.get_latest_market_sentiment_snapshot(session)
    if snap is None:
        return _envelope(
            section_status="empty",
            data=None,
            as_of=None,
            freshness_sla_minutes=V2_5_METRICS_SLA_MINUTES,
            status_reason="No deterministic market sentiment snapshot has been computed yet.",
            coverage_note=(
                "Market sentiment is computed deterministically within SMIP's tracked Solana universe "
                "(is_exhaustive=False); social sentiment remains deferred."
            ),
        )

    age = _age_minutes(now_utc, snap.computed_at)
    is_stale = age is not None and age > V2_5_METRICS_SLA_MINUTES
    reasons: list[str] = []
    if is_stale and age is not None:
        reasons.append(f"Latest sentiment snapshot is {age:.0f}m old (SLA {V2_5_METRICS_SLA_MINUTES}m).")
    if snap.status == "insufficient_data":
        reasons.append(
            f"Insufficient pillar completeness ({snap.pillar_completeness}); composite score is withheld."
        )

    cov_note = (
        snap.coverage_metadata.get("coverage_disclosure")
        if isinstance(snap.coverage_metadata, dict)
        else None
    ) or "Computed within SMIP's tracked Solana universe (is_exhaustive=False)."

    return _envelope(
        section_status="stale" if is_stale else "available",
        data={
            "id": snap.id,
            "methodology_version": snap.methodology_version,
            "status": snap.status,
            "composite_score": str(snap.composite_score) if snap.composite_score is not None else None,
            "classification": snap.classification,
            "pillar_completeness": str(snap.pillar_completeness),
            "confidence": snap.confidence,
            "computed_at": snap.computed_at.isoformat(),
            "window_start": snap.window_start.isoformat(),
            "window_end": snap.window_end.isoformat(),
            "contributing_indicators": snap.contributing_indicators,
            "coverage_metadata": snap.coverage_metadata,
            "limitations": snap.limitations,
            "analytical_disclaimer": (
                "Descriptive summary of observed conditions within SMIP's tracked universe only; "
                "never a price forecast or trading signal."
            ),
        },
        as_of=snap.computed_at,
        freshness_sla_minutes=V2_5_METRICS_SLA_MINUTES,
        status_reason=" ".join(reasons) if reasons else None,
        coverage_note=cov_note,
    )


async def build_onchain_activity_section(
    session: AsyncSession,
    *,
    now_utc: datetime,
) -> dict[str, Any]:
    """Assemble the live V2.5 On-Chain Activity editorial section strictly separating DEX vs. network telemetry."""
    dex_snap = await metrics_repo.get_latest_onchain_activity_snapshot(
        session, activity_scope="dex_aggregate"
    )
    net_snap = await metrics_repo.get_latest_onchain_activity_snapshot(
        session, activity_scope="network"
    )
    deferred_note = (
        "Tracked DEX metrics cover monitored/eligible pools only (is_exhaustive=False). "
        "Network telemetry covers current Solana RPC total TPS (including consensus votes) and epoch progress only; "
        "non-vote TPS, network-wide DAA, total transfer volume, notable wallet transfers, and unique economic traders remain deferred."
    )

    if dex_snap is None and net_snap is None:
        return _envelope(
            section_status="empty",
            data=None,
            as_of=None,
            freshness_sla_minutes=V2_5_METRICS_SLA_MINUTES,
            status_reason="No on-chain DEX aggregate or Solana network telemetry snapshots have been computed yet.",
            coverage_note=deferred_note,
        )

    def _serialize_scope(snap: Any) -> tuple[dict[str, Any] | None, bool, datetime | None]:
        if snap is None:
            return None, False, None
        age = _age_minutes(now_utc, snap.computed_at)
        stale = bool(snap.is_stale or (age is not None and age > V2_5_METRICS_SLA_MINUTES))
        return (
            {
                "id": snap.id,
                "activity_scope": snap.activity_scope,
                "source_provider": snap.source_provider,
                "is_exhaustive": snap.is_exhaustive,
                "is_stale": stale,
                "computed_at": snap.computed_at.isoformat(),
                "window_start": snap.window_start.isoformat(),
                "window_end": snap.window_end.isoformat(),
                "metrics_json": snap.metrics_json,
                "coverage_metadata": snap.coverage_metadata,
                "limitations": snap.limitations,
            },
            stale,
            snap.computed_at,
        )

    dex_data, dex_stale, dex_ts = _serialize_scope(dex_snap)
    net_data, net_stale, net_ts = _serialize_scope(net_snap)
    timestamps = [ts for ts in (dex_ts, net_ts) if ts is not None]
    newest_ts = max(timestamps) if timestamps else None
    any_stale = (dex_data is not None and dex_stale) or (net_data is not None and net_stale)

    reasons: list[str] = []
    if dex_data is None:
        reasons.append("Tracked DEX aggregate snapshot is not yet available.")
    elif dex_stale:
        reasons.append("Tracked DEX aggregate snapshot is stale or incomplete.")
    if net_data is None:
        reasons.append("Solana network throughput telemetry snapshot is not yet available.")
    elif net_stale:
        reasons.append("Solana network throughput telemetry snapshot is stale or incomplete.")

    return _envelope(
        section_status="stale" if any_stale else "available",
        data={
            "dex_aggregate": dex_data,
            "network": net_data,
            "deferred_metrics_note": deferred_note,
        },
        as_of=newest_ts,
        freshness_sla_minutes=V2_5_METRICS_SLA_MINUTES,
        status_reason=" ".join(reasons) if reasons else None,
        coverage_note=deferred_note,
    )


async def build_compact_market_snapshot_section(
    session: AsyncSession,
    *,
    now_utc: datetime,
    coverage_snap: coverage_repo.PoolCoverageSnapshot | None = None,
) -> dict[str, Any]:
    sla_minutes = DEFAULT_FRESHNESS_SLA_MINUTES.get("token_market_snapshots", 60)
    cov = coverage_snap or await coverage_repo.collect_pool_coverage(session, now_utc=now_utc)

    latest_subq = (
        select(
            TokenMarketSnapshot.asset_id,
            func.max(TokenMarketSnapshot.observed_at).label("max_obs"),
        )
        .group_by(TokenMarketSnapshot.asset_id)
        .subquery()
    )
    rows = (
        await session.execute(
            select(Asset, TokenMarketSnapshot)
            .join(TokenMarketSnapshot, TokenMarketSnapshot.asset_id == Asset.id)
            .join(
                latest_subq,
                (TokenMarketSnapshot.asset_id == latest_subq.c.asset_id)
                & (TokenMarketSnapshot.observed_at == latest_subq.c.max_obs),
            )
            .where(Asset.is_active.is_(True))
        )
    ).all()

    if not rows:
        return _envelope(
            section_status="empty",
            data=None,
            as_of=None,
            freshness_sla_minutes=sla_minutes,
            status_reason="No aggregated market snapshots are available yet.",
            coverage_note=cov.coverage_note,
        )

    sol_row = next(
        ((a, s) for a, s in rows if a.mint_address == WRAPPED_SOL_MINT or (a.symbol or "").upper() == "SOL"),
        None,
    )
    advancing = sum(
        1 for _, s in rows if s.price_change_24h_pct is not None and s.price_change_24h_pct > Decimal("0")
    )
    declining = sum(
        1 for _, s in rows if s.price_change_24h_pct is not None and s.price_change_24h_pct < Decimal("0")
    )
    unchanged = sum(
        1 for _, s in rows if s.price_change_24h_pct is not None and s.price_change_24h_pct == Decimal("0")
    )
    newest_ts = max(s.observed_at for _, s in rows)
    age = _age_minutes(now_utc, newest_ts)
    is_stale = age is not None and age > sla_minutes

    return _envelope(
        section_status="stale" if is_stale else "available",
        data={
            "sol_price_usd": sol_row[1].aggregated_price_usd if sol_row else None,
            "sol_price_change_24h_pct": sol_row[1].price_change_24h_pct if sol_row else None,
            "sol_market_cap_usd": sol_row[1].aggregated_market_cap_usd if sol_row else None,
            "sol_volume_24h_usd": sol_row[1].aggregated_volume_24h_usd if sol_row else None,
            "tracked_assets_count": len(rows),
            "breadth_advancing": advancing,
            "breadth_declining": declining,
            "breadth_unchanged": unchanged,
            "monitored_pools_count": cov.lifecycle.monitored,
            "eligible_pools_count": cov.lifecycle.eligible,
            "probation_pools_count": cov.lifecycle.probation,
            "discovered_pools_count": cov.lifecycle.total_pools,
            "is_exhaustive_coverage": cov.is_exhaustive,
        },
        as_of=newest_ts,
        freshness_sla_minutes=sla_minutes,
        status_reason=(
            f"Market snapshot observations are {age:.0f}m old (SLA {sla_minutes}m)."
            if is_stale and age is not None
            else None
        ),
        coverage_note=cov.coverage_note,
    )


async def assemble_editorial_section(
    session: AsyncSession,
    *,
    section_name: str,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    now = now_utc or datetime.now(timezone.utc)
    cov = await coverage_repo.collect_pool_coverage(session, now_utc=now)
    cov_note = cov.coverage_note

    if section_name == "lead_daily_brief":
        return await build_lead_daily_brief_section(session, now_utc=now, coverage_note=cov_note)
    if section_name == "latest_research":
        return await build_latest_research_section(session, now_utc=now, coverage_note=cov_note)
    if section_name == "market_movers":
        return await build_market_movers_section(session, now_utc=now, coverage_note=cov_note)
    if section_name == "volume_anomalies":
        return await _build_event_driven_section(
            session,
            now_utc=now,
            event_types=("pool_volume_spike", "anomalous_trade", "orderflow_imbalance"),
            report_type="volume_anomalies",
            empty_reason="No unusual trading volume events or Volume Anomalies reports are currently recorded.",
            coverage_note=cov_note,
        )
    if section_name == "liquidity_watch":
        return await _build_event_driven_section(
            session,
            now_utc=now,
            event_types=("liquidity_shift", "pool_concentration"),
            report_type="liquidity_watch",
            empty_reason="No material liquidity shift events or Liquidity Watch reports are currently recorded.",
            coverage_note=cov_note,
        )
    if section_name == "emerging_tokens":
        return await build_emerging_tokens_section(session, now_utc=now, coverage_note=cov_note)
    if section_name == "ecosystem_news":
        return await build_ecosystem_news_section(session, now_utc=now)
    if section_name == "market_sentiment":
        return await build_market_sentiment_section(session, now_utc=now)
    if section_name == "onchain_activity":
        return await build_onchain_activity_section(session, now_utc=now)
    if section_name == "compact_market_snapshot":
        return await build_compact_market_snapshot_section(session, now_utc=now, coverage_snap=cov)
    raise KeyError(f"Unknown editorial section: {section_name!r}")


async def assemble_editorial_homepage(
    session: AsyncSession,
    *,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Assemble the complete 10-section V2.4 editorial homepage payload server-side."""
    now = now_utc or datetime.now(timezone.utc)
    cov = await coverage_repo.collect_pool_coverage(session, now_utc=now)
    cov_note = cov.coverage_note

    lead_daily_brief = await build_lead_daily_brief_section(session, now_utc=now, coverage_note=cov_note)
    lead_id = (
        lead_daily_brief["data"]["id"]
        if isinstance(lead_daily_brief.get("data"), dict)
        else None
    )
    latest_research = await build_latest_research_section(
        session,
        now_utc=now,
        exclude_report_id=lead_id,
        coverage_note=cov_note,
    )
    market_movers = await build_market_movers_section(session, now_utc=now, coverage_note=cov_note)
    volume_anomalies = await _build_event_driven_section(
        session,
        now_utc=now,
        event_types=("pool_volume_spike", "anomalous_trade", "orderflow_imbalance"),
        report_type="volume_anomalies",
        empty_reason="No unusual trading volume events or Volume Anomalies reports are currently recorded.",
        coverage_note=cov_note,
    )
    liquidity_watch = await _build_event_driven_section(
        session,
        now_utc=now,
        event_types=("liquidity_shift", "pool_concentration"),
        report_type="liquidity_watch",
        empty_reason="No material liquidity shift events or Liquidity Watch reports are currently recorded.",
        coverage_note=cov_note,
    )
    emerging_tokens = await build_emerging_tokens_section(session, now_utc=now, coverage_note=cov_note)
    ecosystem_news = await build_ecosystem_news_section(session, now_utc=now)
    market_sentiment = await build_market_sentiment_section(session, now_utc=now)
    onchain_activity = await build_onchain_activity_section(session, now_utc=now)
    compact_market_snapshot = await build_compact_market_snapshot_section(
        session, now_utc=now, coverage_snap=cov
    )

    return {
        "as_of": now,
        "coverage_note": cov_note,
        "lead_daily_brief": lead_daily_brief,
        "latest_research": latest_research,
        "market_movers": market_movers,
        "volume_anomalies": volume_anomalies,
        "liquidity_watch": liquidity_watch,
        "emerging_tokens": emerging_tokens,
        "ecosystem_news": ecosystem_news,
        "market_sentiment": market_sentiment,
        "onchain_activity": onchain_activity,
        "compact_market_snapshot": compact_market_snapshot,
    }
