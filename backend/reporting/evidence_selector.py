"""Deterministic, bounded evidence selector reading normalized PostgreSQL records.

Testable completely independently of Gemini. Never executes raw SQL or exposes
credentials, and explicitly records data gaps, staleness, WSOL supply caveats,
and holder subject_type distinctions.
"""

from datetime import datetime, timedelta, timezone
from typing import Any
import uuid
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ingestion.monitoring import DEFAULT_FRESHNESS_SLA_MINUTES
from backend.ingestion.normalizers.supply import WRAPPED_SOL_MINT
from backend.ingestion.serialization import to_jsonb_safe
from backend.ingestion.timestamps import require_utc_datetime
from backend.models.intelligence import AiReport, IntelligenceEvent
from backend.models.metrics import MarketSentimentSnapshot
from backend.models.onchain import NewsItem, TokenHolderSnapshot
from backend.models.registry import Asset, Dex, Pool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.reporting.schemas import (
    EvidenceItem,
    EvidencePackage,
    ReportRelationCandidate,
    ReportScope,
)
from backend.reporting.taxonomy import (
    SECONDARY_REPORT_TYPES,
    ReportType,
    compute_reporting_window,
    get_report_template,
)
from backend.repositories import coverage as coverage_repo
from backend.repositories import metrics as metrics_repo
from backend.repositories import read as read_repo


class _EvidenceBuilder:
    def __init__(self, *, checked_at: datetime) -> None:
        self.checked_at = checked_at
        self.items: list[EvidenceItem] = []
        self.gaps: list[str] = []
        self.relations: list[ReportRelationCandidate] = []
        self._relation_keys: set[tuple[str, Any]] = set()
        self.has_stale_data: bool = False
        self._counter = 0

    def add_relation(
        self,
        relation_type: str,
        *,
        related_report_id: uuid.UUID | None = None,
        intelligence_event_id: uuid.UUID | None = None,
        asset_id: uuid.UUID | None = None,
        pool_id: uuid.UUID | None = None,
        news_item_id: int | None = None,
    ) -> None:
        target = (
            related_report_id
            or intelligence_event_id
            or asset_id
            or pool_id
            or news_item_id
        )
        if target is None:
            return
        key = (relation_type, target)
        if key in self._relation_keys:
            return
        self._relation_keys.add(key)
        self.relations.append(
            ReportRelationCandidate(
                relation_type=relation_type,  # type: ignore[arg-type]
                related_report_id=related_report_id,
                intelligence_event_id=intelligence_event_id,
                asset_id=asset_id,
                pool_id=pool_id,
                news_item_id=news_item_id,
            )
        )

    def add(
        self,
        *,
        evidence_type: str,
        source: str,
        record_id: str,
        observed_at: datetime | None,
        ingested_at: datetime | None,
        ingestion_run_id: Any,
        raw_api_response_id: int | None,
        snapshot: dict[str, Any],
        source_url: str | None = None,
    ) -> None:
        self._counter += 1
        ev_id = f"EV-{self._counter:03d}"
        self.items.append(
            EvidenceItem(
                evidence_id=ev_id,
                evidence_type=evidence_type,
                source=source,
                record_id=record_id,
                observed_at=observed_at,
                ingested_at=ingested_at,
                ingestion_run_id=ingestion_run_id,
                raw_api_response_id=raw_api_response_id,
                source_url=source_url,
                snapshot=to_jsonb_safe(snapshot),
            )
        )

    def check_freshness(self, table_name: str, latest_ts: datetime | None, label: str) -> None:
        if latest_ts is None:
            self.has_stale_data = True
            self.gaps.append(f"No {label} observations available.")
            return
        age_min = (self.checked_at - latest_ts).total_seconds() / 60.0
        sla = DEFAULT_FRESHNESS_SLA_MINUTES.get(table_name, 60)
        if age_min > sla:
            self.has_stale_data = True
            self.gaps.append(
                f"{label} data is stale (latest observation {age_min:.1f}m old; SLA {sla}m)."
            )

    def build_package(
        self,
        *,
        scope: ReportScope,
        subject_label: str,
        asset_id: Any,
        pool_id: Any,
        report_type: ReportType = "legacy_v1",
        coverage_start_at: datetime | None = None,
        coverage_end_at: datetime | None = None,
    ) -> EvidencePackage:
        timestamps = [item.observed_at for item in self.items if item.observed_at is not None]
        earliest = min(timestamps) if timestamps else None
        latest = max(timestamps) if timestamps else None
        freshness = "historical_stale" if (self.has_stale_data or latest is None) else "current"
        return EvidencePackage(
            scope=scope,
            as_of=latest or self.checked_at,
            subject_label=subject_label,
            asset_id=asset_id,
            pool_id=pool_id,
            items=tuple(self.items),
            data_gaps=tuple(self.gaps),
            report_freshness=freshness,
            latest_evidence_at=latest,
            earliest_evidence_at=earliest,
            report_type=report_type,
            coverage_start_at=coverage_start_at,
            coverage_end_at=coverage_end_at,
            relations=tuple(self.relations),
        )


async def _list_latest_holders(session: AsyncSession, asset_id: Any, limit: int = 10) -> list[TokenHolderSnapshot]:
    stmt = (
        select(TokenHolderSnapshot)
        .where(TokenHolderSnapshot.asset_id == asset_id)
        .order_by(desc(TokenHolderSnapshot.observed_at), TokenHolderSnapshot.rank.asc().nulls_last())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def select_evidence_package(
    session: AsyncSession,
    *,
    scope: ReportScope,
    mint_address: str | None = None,
    pool_address: str | None = None,
    as_of: datetime | None = None,
) -> EvidencePackage:
    """Deterministically assemble a bounded EvidencePackage from PostgreSQL."""
    now = require_utc_datetime(as_of, field_name="as_of") if as_of is not None else datetime.now(timezone.utc)
    builder = _EvidenceBuilder(checked_at=now)

    if scope == "market":
        return await _select_market_evidence(session, builder)
    if scope == "asset":
        if not mint_address:
            raise ValueError("mint_address is required for scope='asset'")
        return await _select_asset_evidence(session, builder, mint_address=mint_address)
    if scope == "pool":
        if not pool_address:
            raise ValueError("pool_address is required for scope='pool'")
        return await _select_pool_evidence(session, builder, pool_address=pool_address)
    raise ValueError(f"Unsupported report scope: {scope!r}")


async def _select_market_evidence(session: AsyncSession, builder: _EvidenceBuilder) -> EvidencePackage:
    assets, _ = await read_repo.list_assets(session, active_only=True, limit=10, offset=0)
    latest_mkt_ts: datetime | None = None
    for asset in assets:
        snaps, _ = await read_repo.list_asset_market_snapshots(session, asset_id=asset.id, limit=2, offset=0)
        if len(snaps) < 2:
            builder.gaps.append(
                f"Insufficient aggregated market history for {asset.symbol or asset.mint_address} ({len(snaps)} snapshot(s))."
            )
        if asset.mint_address == WRAPPED_SOL_MINT:
            builder.gaps.append(
                "SOL mint So1111...112 is Wrapped SOL (WSOL); SPL mint supply is not native/circulating SOL supply."
            )
        for snap in snaps:
            if latest_mkt_ts is None or snap.observed_at > latest_mkt_ts:
                latest_mkt_ts = snap.observed_at
            builder.add(
                evidence_type="token_market_snapshot",
                source=snap.source,
                record_id=str(snap.id),
                observed_at=snap.observed_at,
                ingested_at=snap.ingested_at,
                ingestion_run_id=snap.ingestion_run_id,
                raw_api_response_id=snap.raw_api_response_id,
                snapshot={
                    "metric_scope": "aggregated_token_market",
                    "symbol": asset.symbol,
                    "mint_address": asset.mint_address,
                    "aggregated_price_usd": snap.aggregated_price_usd,
                    "aggregated_market_cap_usd": snap.aggregated_market_cap_usd,
                    "aggregated_fdv_usd": snap.aggregated_fdv_usd,
                    "aggregated_volume_24h_usd": snap.aggregated_volume_24h_usd,
                    "price_change_24h_pct": snap.price_change_24h_pct,
                },
            )
    builder.check_freshness("token_market_snapshots", latest_mkt_ts, "aggregated token market")

    pool_rows, _ = await read_repo.list_pools(session, limit=10, offset=0)
    latest_pool_ts: datetime | None = None
    latest_pool_map = await read_repo.get_latest_pool_snapshots(session, pool_ids=[p.id for p, _ in pool_rows])
    for pool, dex in pool_rows:
        ps = latest_pool_map.get(pool.id)
        if ps is None:
            builder.gaps.append(f"No pool snapshot available for {pool.name or pool.pool_address}.")
            continue
        if latest_pool_ts is None or ps.observed_at > latest_pool_ts:
            latest_pool_ts = ps.observed_at
        builder.add(
            evidence_type="pool_snapshot",
            source=ps.source,
            record_id=str(ps.id),
            observed_at=ps.observed_at,
            ingested_at=ps.ingested_at,
            ingestion_run_id=ps.ingestion_run_id,
            raw_api_response_id=ps.raw_api_response_id,
            snapshot={
                "metric_scope": "pool_specific_dex",
                "pool_name": pool.name,
                "pool_address": pool.pool_address,
                "dex": dex.name if dex else None,
                "pool_base_price_usd": ps.pool_base_price_usd,
                "pool_quote_price_usd": ps.pool_quote_price_usd,
                "pool_liquidity_usd": ps.pool_liquidity_usd,
                "pool_volume_24h_usd": ps.pool_volume_24h_usd,
                "pool_volume_1h_usd": ps.pool_volume_1h_usd,
                "buys_24h": ps.buys_24h,
                "sells_24h": ps.sells_24h,
            },
        )
    builder.check_freshness("pool_snapshots", latest_pool_ts, "pool snapshot")

    events, _ = await read_repo.list_intelligence_events(session, limit=10, offset=0)
    if not events:
        builder.gaps.append("No deterministic intelligence anomaly events currently triggered.")
    for ev in events:
        builder.add(
            evidence_type="intelligence_event",
            source=ev.source,
            record_id=str(ev.id),
            observed_at=ev.detected_at,
            ingested_at=ev.created_at,
            ingestion_run_id=None,
            raw_api_response_id=None,
            snapshot={
                "event_type": ev.event_type,
                "severity": ev.severity,
                "title": ev.title,
                "summary": ev.summary,
                "metrics": ev.metrics_json,
            },
        )

    news, _ = await read_repo.list_news_items(session, limit=8, offset=0)
    for item in news:
        builder.add(
            evidence_type="news_item",
            source=item.source,
            record_id=str(item.id),
            observed_at=item.published_at,
            ingested_at=item.ingested_at,
            ingestion_run_id=item.ingestion_run_id,
            raw_api_response_id=item.raw_api_response_id,
            source_url=item.url,
            snapshot={
                "untrusted_provider_text": True,
                "title": item.title,
                "source_name": item.source_name,
                "related_coin_ids": item.related_coin_ids,
                "published_at": item.published_at,
            },
        )

    return builder.build_package(
        scope="market",
        subject_label="Solana Market Overview",
        asset_id=None,
        pool_id=None,
    )


async def _select_asset_evidence(
    session: AsyncSession,
    builder: _EvidenceBuilder,
    *,
    mint_address: str,
) -> EvidencePackage:
    asset = await read_repo.get_asset_by_mint(session, mint_address)
    if asset is None:
        raise LookupError(f"Asset not found for mint_address={mint_address!r}")

    label = f"{asset.symbol or 'UNKNOWN'} ({asset.mint_address})"
    if asset.mint_address == WRAPPED_SOL_MINT:
        builder.gaps.append(
            "So1111...112 is Wrapped SOL (WSOL); its SPL total_supply is wrapped mint supply only, not native/circulating SOL supply."
        )

    snaps, _ = await read_repo.list_asset_market_snapshots(session, asset_id=asset.id, limit=10, offset=0)
    builder.check_freshness("token_market_snapshots", snaps[0].observed_at if snaps else None, f"{asset.symbol} aggregated market")
    if len(snaps) < 2:
        builder.gaps.append(f"Insufficient historical market snapshots for {asset.symbol} ({len(snaps)} available).")
    for snap in snaps:
        builder.add(
            evidence_type="token_market_snapshot",
            source=snap.source,
            record_id=str(snap.id),
            observed_at=snap.observed_at,
            ingested_at=snap.ingested_at,
            ingestion_run_id=snap.ingestion_run_id,
            raw_api_response_id=snap.raw_api_response_id,
            snapshot={
                "metric_scope": "aggregated_token_market",
                "symbol": asset.symbol,
                "mint_address": asset.mint_address,
                "aggregated_price_usd": snap.aggregated_price_usd,
                "aggregated_market_cap_usd": snap.aggregated_market_cap_usd,
                "aggregated_fdv_usd": snap.aggregated_fdv_usd,
                "aggregated_volume_24h_usd": snap.aggregated_volume_24h_usd,
                "price_change_24h_pct": snap.price_change_24h_pct,
            },
        )

    pool_links = await read_repo.list_pools_for_asset(session, asset_id=asset.id)
    latest_pool_map = await read_repo.get_latest_pool_snapshots(session, pool_ids=[p.id for p, _, _ in pool_links])
    for pool, dex, pos in pool_links:
        ps = latest_pool_map.get(pool.id)
        if ps is None:
            continue
        builder.add(
            evidence_type="pool_snapshot",
            source=ps.source,
            record_id=str(ps.id),
            observed_at=ps.observed_at,
            ingested_at=ps.ingested_at,
            ingestion_run_id=ps.ingestion_run_id,
            raw_api_response_id=ps.raw_api_response_id,
            snapshot={
                "metric_scope": "pool_specific_dex",
                "pool_name": pool.name,
                "pool_address": pool.pool_address,
                "dex": dex.name if dex else None,
                "asset_token_position": "base" if pos == 0 else ("quote" if pos == 1 else "unknown"),
                "pool_base_price_usd": ps.pool_base_price_usd,
                "pool_quote_price_usd": ps.pool_quote_price_usd,
                "pool_liquidity_usd": ps.pool_liquidity_usd,
                "pool_volume_24h_usd": ps.pool_volume_24h_usd,
                "buys_24h": ps.buys_24h,
                "sells_24h": ps.sells_24h,
            },
        )

    holders = await _list_latest_holders(session, asset.id, limit=10)
    if holders:
        has_verified_owners = any(h.subject_type == "wallet_owner" for h in holders)
        if not has_verified_owners:
            builder.gaps.append(
                "Holder records are provider_unclassified or token_account only; verified wallet-owner concentration is unavailable."
            )
        for h in holders:
            builder.add(
                evidence_type="token_holder_snapshot",
                source=h.source,
                record_id=str(h.id),
                observed_at=h.observed_at,
                ingested_at=h.ingested_at,
                ingestion_run_id=h.ingestion_run_id,
                raw_api_response_id=h.raw_api_response_id,
                snapshot={
                    "subject_type": h.subject_type,
                    "verified_wallet_owner": h.subject_type == "wallet_owner",
                    "rank": h.rank,
                    "subject_address": h.subject_address,
                    "provider_label": h.label,
                    "is_lp_or_program": h.is_lp_or_program,
                    "amount": h.amount,
                    "pct_supply": h.pct_supply,
                    "value_usd": h.value_usd,
                },
            )
    else:
        builder.gaps.append(f"No holder snapshots available for {asset.symbol}.")

    events, _ = await read_repo.list_intelligence_events(session, asset_id=asset.id, limit=10, offset=0)
    for ev in events:
        builder.add(
            evidence_type="intelligence_event",
            source=ev.source,
            record_id=str(ev.id),
            observed_at=ev.detected_at,
            ingested_at=ev.created_at,
            ingestion_run_id=None,
            raw_api_response_id=None,
            snapshot={
                "event_type": ev.event_type,
                "severity": ev.severity,
                "title": ev.title,
                "summary": ev.summary,
                "metrics": ev.metrics_json,
            },
        )

    if asset.coingecko_id:
        news, _ = await read_repo.list_news_items(session, coingecko_id=asset.coingecko_id, limit=6, offset=0)
        for item in news:
            builder.add(
                evidence_type="news_item",
                source=item.source,
                record_id=str(item.id),
                observed_at=item.published_at,
                ingested_at=item.ingested_at,
                ingestion_run_id=item.ingestion_run_id,
                raw_api_response_id=item.raw_api_response_id,
                source_url=item.url,
                snapshot={
                    "untrusted_provider_text": True,
                    "title": item.title,
                    "source_name": item.source_name,
                    "published_at": item.published_at,
                },
            )
    else:
        builder.gaps.append(f"Asset {asset.symbol} has no verified coingecko_id; asset-filtered news is unavailable.")

    return builder.build_package(
        scope="asset",
        subject_label=label,
        asset_id=asset.id,
        pool_id=None,
    )


async def _select_pool_evidence(
    session: AsyncSession,
    builder: _EvidenceBuilder,
    *,
    pool_address: str,
) -> EvidencePackage:
    found = await read_repo.get_pool_by_address(session, pool_address)
    if found is None:
        raise LookupError(f"Pool not found for pool_address={pool_address!r}")
    pool, dex = found
    label = f"{pool.name or pool.pool_address} ({dex.name if dex else 'Unknown DEX'})"

    # Latest pool snapshots (up to 10)
    from backend.models.snapshots import PoolSnapshot

    ps_rows = list(
        (
            await session.execute(
                select(PoolSnapshot)
                .where(PoolSnapshot.pool_id == pool.id)
                .order_by(desc(PoolSnapshot.observed_at), desc(PoolSnapshot.id))
                .limit(10)
            )
        )
        .scalars()
        .all()
    )
    builder.check_freshness("pool_snapshots", ps_rows[0].observed_at if ps_rows else None, f"{label} pool snapshots")
    for ps in ps_rows:
        builder.add(
            evidence_type="pool_snapshot",
            source=ps.source,
            record_id=str(ps.id),
            observed_at=ps.observed_at,
            ingested_at=ps.ingested_at,
            ingestion_run_id=ps.ingestion_run_id,
            raw_api_response_id=ps.raw_api_response_id,
            snapshot={
                "metric_scope": "pool_specific_dex",
                "pool_name": pool.name,
                "pool_base_price_usd": ps.pool_base_price_usd,
                "pool_quote_price_usd": ps.pool_quote_price_usd,
                "pool_liquidity_usd": ps.pool_liquidity_usd,
                "pool_volume_24h_usd": ps.pool_volume_24h_usd,
                "pool_volume_1h_usd": ps.pool_volume_1h_usd,
                "buys_24h": ps.buys_24h,
                "sells_24h": ps.sells_24h,
                "unique_traders_24h": ps.unique_traders_24h,
            },
        )

    # Recent hourly OHLCV candles (up to 12)
    candles, _ = await read_repo.list_pool_ohlcv(session, pool_id=pool.id, timeframe="hour", limit=12, offset=0)
    builder.check_freshness("ohlcv_candles", candles[0].open_time if candles else None, f"{label} hourly OHLCV")
    for c in candles:
        builder.add(
            evidence_type="ohlcv_candle",
            source=c.source,
            record_id=str(c.id),
            observed_at=c.open_time,
            ingested_at=c.ingested_at,
            ingestion_run_id=c.ingestion_run_id,
            raw_api_response_id=c.raw_api_response_id,
            snapshot={
                "timeframe": c.timeframe,
                "open_time": c.open_time,
                "open": c.open,
                "high": c.high,
                "low": c.low,
                "close": c.close,
                "pool_volume_usd": c.pool_volume_usd,
            },
        )

    # Recent pool trades (up to 10)
    trades, _ = await read_repo.list_pool_trades(session, pool_id=pool.id, limit=10, offset=0)
    builder.check_freshness("pool_trades", trades[0].traded_at if trades else None, f"{label} pool trades")
    for t in trades:
        builder.add(
            evidence_type="pool_trade",
            source=t.source,
            record_id=str(t.id),
            observed_at=t.traded_at,
            ingested_at=t.ingested_at,
            ingestion_run_id=t.ingestion_run_id,
            raw_api_response_id=t.raw_api_response_id,
            snapshot={
                "external_trade_id": t.external_trade_id,
                "kind": t.kind,
                "pool_volume_usd": t.pool_volume_usd,
                "is_anomalous": t.is_anomalous,
                "traded_at": t.traded_at,
            },
        )

    # Constituent assets' latest aggregated snapshots (explicitly separated)
    asset_links = await read_repo.list_assets_for_pool(session, pool_id=pool.id)
    latest_mkt_map = await read_repo.get_latest_token_market_snapshots(
        session, asset_ids=[a.id for a, _ in asset_links]
    )
    for asset, pos in asset_links:
        snap = latest_mkt_map.get(asset.id)
        if snap is None:
            continue
        builder.add(
            evidence_type="token_market_snapshot",
            source=snap.source,
            record_id=str(snap.id),
            observed_at=snap.observed_at,
            ingested_at=snap.ingested_at,
            ingestion_run_id=snap.ingestion_run_id,
            raw_api_response_id=snap.raw_api_response_id,
            snapshot={
                "metric_scope": "aggregated_token_market",
                "pool_position": "base" if pos == 0 else ("quote" if pos == 1 else "unknown"),
                "symbol": asset.symbol,
                "aggregated_price_usd": snap.aggregated_price_usd,
            },
        )

    events, _ = await read_repo.list_intelligence_events(session, pool_id=pool.id, limit=10, offset=0)
    for ev in events:
        builder.add(
            evidence_type="intelligence_event",
            source=ev.source,
            record_id=str(ev.id),
            observed_at=ev.detected_at,
            ingested_at=ev.created_at,
            ingestion_run_id=None,
            raw_api_response_id=None,
            snapshot={
                "event_type": ev.event_type,
                "severity": ev.severity,
                "title": ev.title,
                "summary": ev.summary,
                "metrics": ev.metrics_json,
            },
        )

    return builder.build_package(
        scope="pool",
        subject_label=label,
        asset_id=None,
        pool_id=pool.id,
    )


def _add_intelligence_event_evidence(builder: _EvidenceBuilder, ev: IntelligenceEvent) -> None:
    snapshot: dict[str, Any] = {
        "event_type": ev.event_type,
        "severity": ev.severity,
        "significance_tier": ev.significance_tier,
        "significance_score": ev.significance_score,
        "rule_version": ev.rule_version,
        "title": ev.title,
        "summary": ev.summary,
        "metrics": ev.metrics_json,
    }
    # Surface top-level numeric fields from metrics_json for deterministic NumericClaim verification
    if isinstance(ev.metrics_json, dict):
        for k, v in ev.metrics_json.items():
            if k not in snapshot:
                snapshot[k] = v
    builder.add(
        evidence_type="intelligence_event",
        source=ev.source,
        record_id=str(ev.id),
        observed_at=ev.detected_at,
        ingested_at=ev.created_at,
        ingestion_run_id=None,
        raw_api_response_id=None,
        snapshot=snapshot,
    )
    builder.add_relation("references_event", intelligence_event_id=ev.id)
    if ev.asset_id is not None:
        builder.add_relation("covers_asset", asset_id=ev.asset_id)
    if ev.pool_id is not None:
        builder.add_relation("covers_pool", pool_id=ev.pool_id)


async def _add_pool_snapshots_for_ids(
    session: AsyncSession,
    builder: _EvidenceBuilder,
    pool_ids: list[uuid.UUID],
    *,
    limit: int = 8,
) -> datetime | None:
    """Attach latest pool_snapshot evidence for the given pool IDs and return newest observed_at."""
    if not pool_ids:
        return None
    bounded_ids = list(dict.fromkeys(pool_ids))[:limit]
    rows = (
        await session.execute(
            select(Pool, Dex)
            .outerjoin(Dex, Pool.dex_id == Dex.id)
            .where(Pool.id.in_(bounded_ids))
        )
    ).all()
    pool_map = {pool.id: (pool, dex) for pool, dex in rows}
    latest_map = await read_repo.get_latest_pool_snapshots(session, pool_ids=bounded_ids)

    newest: datetime | None = None
    for pid in bounded_ids:
        entry = pool_map.get(pid)
        ps = latest_map.get(pid)
        if entry is None or ps is None:
            continue
        pool, dex = entry
        if newest is None or ps.observed_at > newest:
            newest = ps.observed_at
        builder.add(
            evidence_type="pool_snapshot",
            source=ps.source,
            record_id=str(ps.id),
            observed_at=ps.observed_at,
            ingested_at=ps.ingested_at,
            ingestion_run_id=ps.ingestion_run_id,
            raw_api_response_id=ps.raw_api_response_id,
            snapshot={
                "metric_scope": "pool_specific_dex",
                "pool_name": pool.name,
                "pool_address": pool.pool_address,
                "dex": dex.name if dex else None,
                "monitoring_status": pool.monitoring_status,
                "monitoring_tier": pool.monitoring_tier,
                "pool_base_price_usd": ps.pool_base_price_usd,
                "pool_quote_price_usd": ps.pool_quote_price_usd,
                "pool_liquidity_usd": ps.pool_liquidity_usd,
                "pool_volume_24h_usd": ps.pool_volume_24h_usd,
                "pool_volume_1h_usd": ps.pool_volume_1h_usd,
                "buys_24h": ps.buys_24h,
                "sells_24h": ps.sells_24h,
            },
        )
        builder.add_relation("covers_pool", pool_id=pool.id)
    return newest


async def _add_asset_snapshots_for_ids(
    session: AsyncSession,
    builder: _EvidenceBuilder,
    asset_ids: list[uuid.UUID],
    *,
    limit: int = 8,
) -> datetime | None:
    """Attach latest token_market_snapshot evidence for the given asset IDs and return newest observed_at."""
    if not asset_ids:
        return None
    bounded_ids = list(dict.fromkeys(asset_ids))[:limit]
    assets = list(
        (await session.execute(select(Asset).where(Asset.id.in_(bounded_ids)))).scalars().all()
    )
    asset_map = {a.id: a for a in assets}
    latest_map = await read_repo.get_latest_token_market_snapshots(session, asset_ids=bounded_ids)

    newest: datetime | None = None
    for aid in bounded_ids:
        asset = asset_map.get(aid)
        snap = latest_map.get(aid)
        if asset is None or snap is None:
            continue
        if asset.mint_address == WRAPPED_SOL_MINT:
            wsol_note = (
                "SOL mint So1111...112 is Wrapped SOL (WSOL); SPL mint supply is not native/circulating SOL supply."
            )
            if wsol_note not in builder.gaps:
                builder.gaps.append(wsol_note)
        if newest is None or snap.observed_at > newest:
            newest = snap.observed_at
        builder.add(
            evidence_type="token_market_snapshot",
            source=snap.source,
            record_id=str(snap.id),
            observed_at=snap.observed_at,
            ingested_at=snap.ingested_at,
            ingestion_run_id=snap.ingestion_run_id,
            raw_api_response_id=snap.raw_api_response_id,
            snapshot={
                "metric_scope": "aggregated_token_market",
                "symbol": asset.symbol,
                "mint_address": asset.mint_address,
                "aggregated_price_usd": snap.aggregated_price_usd,
                "aggregated_market_cap_usd": snap.aggregated_market_cap_usd,
                "aggregated_fdv_usd": snap.aggregated_fdv_usd,
                "aggregated_volume_24h_usd": snap.aggregated_volume_24h_usd,
                "price_change_24h_pct": snap.price_change_24h_pct,
            },
        )
        builder.add_relation("covers_asset", asset_id=asset.id)
    return newest


async def _list_window_events(
    session: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
    event_types: tuple[str, ...] = (),
    limit: int = 12,
) -> list[IntelligenceEvent]:
    stmt = select(IntelligenceEvent).where(
        IntelligenceEvent.detected_at >= window_start,
        IntelligenceEvent.detected_at <= window_end,
    )
    if event_types:
        stmt = stmt.where(IntelligenceEvent.event_type.in_(list(event_types)))
    stmt = stmt.order_by(
        desc(IntelligenceEvent.significance_score).nulls_last(),
        desc(IntelligenceEvent.detected_at),
        desc(IntelligenceEvent.id),
    ).limit(limit)
    return list((await session.execute(stmt)).scalars().all())


async def _list_published_reports_for_synthesis(
    session: AsyncSession,
    *,
    report_types: tuple[str, ...],
    window_start: datetime,
    window_end: datetime,
    limit: int = 12,
) -> list[AiReport]:
    in_published_window = (
        AiReport.published_at.is_not(None)
        & (AiReport.published_at >= window_start)
        & (AiReport.published_at <= window_end)
    )
    in_coverage_window = (
        AiReport.coverage_end_at.is_not(None)
        & (AiReport.coverage_end_at >= window_start)
        & (AiReport.coverage_end_at <= window_end)
    )
    stmt = (
        select(AiReport)
        .where(
            AiReport.visibility == "public",
            AiReport.publication_status == "published",
            AiReport.validation_status == "passed",
            AiReport.report_type.in_(list(report_types)),
            in_published_window | in_coverage_window,
        )
        .order_by(desc(AiReport.published_at), desc(AiReport.id))
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


_V2_5_METRICS_REPORT_TYPES: frozenset[str] = frozenset(
    {"daily_brief", "market_update_6h", "weekly_review", "onchain_activity"}
)
_V2_5_METRICS_SLA_MINUTES = 60


async def _find_sentiment_comparison(
    session: AsyncSession,
    *,
    methodology_version: str,
    target_ts: datetime,
    tolerance: timedelta,
) -> MarketSentimentSnapshot | None:
    rows = (
        await session.execute(
            select(MarketSentimentSnapshot).where(
                MarketSentimentSnapshot.methodology_version == methodology_version,
                MarketSentimentSnapshot.status == "computed",
                MarketSentimentSnapshot.composite_score.is_not(None),
                MarketSentimentSnapshot.computed_at >= target_ts - tolerance,
                MarketSentimentSnapshot.computed_at <= target_ts + tolerance,
            )
        )
    ).scalars().all()
    if not rows:
        return None
    return min(rows, key=lambda r: (abs((r.computed_at - target_ts).total_seconds()), -r.id))


async def _add_v2_5_metrics_evidence(
    session: AsyncSession,
    builder: _EvidenceBuilder,
    *,
    report_type: ReportType,
    now_utc: datetime,
) -> None:
    """Attach latest persisted V2.5 sentiment and on-chain activity snapshots to report evidence."""
    if report_type not in _V2_5_METRICS_REPORT_TYPES:
        return

    # 1. Latest persisted Market Sentiment snapshot (+ 24h / 7d computed comparisons where available).
    latest_sent = await metrics_repo.get_latest_market_sentiment_snapshot(session)
    if latest_sent is None:
        builder.gaps.append(
            "No persisted market sentiment snapshot is available yet; do not fabricate sentiment scores or labels."
        )
    else:
        sent_age_min = (now_utc - latest_sent.computed_at).total_seconds() / 60.0
        sent_stale = sent_age_min > _V2_5_METRICS_SLA_MINUTES
        if sent_stale:
            if report_type == "onchain_activity":
                builder.has_stale_data = True
            builder.gaps.append(
                f"Latest market sentiment snapshot is stale ({sent_age_min:.0f}m old; SLA {_V2_5_METRICS_SLA_MINUTES}m)."
            )
        if latest_sent.status == "insufficient_data":
            builder.gaps.append(
                f"Latest market sentiment snapshot has status='insufficient_data' "
                f"(pillar_completeness={latest_sent.pillar_completeness}); do not present a composite score."
            )

        score_change_24h: str | None = None
        score_change_7d: str | None = None
        if latest_sent.status == "computed" and latest_sent.composite_score is not None:
            prior_24h = await _find_sentiment_comparison(
                session,
                methodology_version=latest_sent.methodology_version,
                target_ts=latest_sent.computed_at - timedelta(hours=24),
                tolerance=timedelta(hours=3),
            )
            if prior_24h is not None and prior_24h.composite_score is not None:
                score_change_24h = str(latest_sent.composite_score - prior_24h.composite_score)

            prior_7d = await _find_sentiment_comparison(
                session,
                methodology_version=latest_sent.methodology_version,
                target_ts=latest_sent.computed_at - timedelta(days=7),
                tolerance=timedelta(hours=6),
            )
            if prior_7d is not None and prior_7d.composite_score is not None:
                score_change_7d = str(latest_sent.composite_score - prior_7d.composite_score)

        sent_snapshot: dict[str, Any] = {
            "methodology_version": latest_sent.methodology_version,
            "status": latest_sent.status,
            "composite_score": (
                str(latest_sent.composite_score) if latest_sent.composite_score is not None else None
            ),
            "classification": latest_sent.classification,
            "pillar_completeness": str(latest_sent.pillar_completeness),
            "confidence": latest_sent.confidence,
            "is_stale": sent_stale,
            "computed_at": latest_sent.computed_at,
            "window_start": latest_sent.window_start,
            "window_end": latest_sent.window_end,
            "contributing_indicators": latest_sent.contributing_indicators,
            "coverage_metadata": latest_sent.coverage_metadata,
            "limitations": latest_sent.limitations,
        }
        if score_change_24h is not None:
            sent_snapshot["score_change_24h"] = score_change_24h
        if score_change_7d is not None:
            sent_snapshot["score_change_7d"] = score_change_7d

        builder.add(
            evidence_type="market_sentiment_snapshot",
            source="smip_sentiment",
            record_id=str(latest_sent.id),
            observed_at=latest_sent.computed_at,
            ingested_at=latest_sent.created_at,
            ingestion_run_id=None,
            raw_api_response_id=None,
            snapshot=sent_snapshot,
        )

    # 2. Latest persisted On-Chain Activity snapshots (`dex_aggregate` and `network`).
    for scope_name in ("dex_aggregate", "network"):
        snap = await metrics_repo.get_latest_onchain_activity_snapshot(
            session, activity_scope=scope_name
        )
        if snap is None:
            builder.gaps.append(
                f"No persisted on-chain activity snapshot for scope={scope_name!r} is available yet."
            )
            continue

        age_min = (now_utc - snap.computed_at).total_seconds() / 60.0
        effective_stale = snap.is_stale or age_min > _V2_5_METRICS_SLA_MINUTES
        if effective_stale:
            if report_type == "onchain_activity":
                builder.has_stale_data = True
            builder.gaps.append(
                f"Latest on-chain activity snapshot ({scope_name}) is stale or incomplete "
                f"({age_min:.0f}m old; SLA {_V2_5_METRICS_SLA_MINUTES}m)."
            )

        flat_snap: dict[str, Any] = {
            "activity_scope": snap.activity_scope,
            "source_provider": snap.source_provider,
            "is_exhaustive": snap.is_exhaustive,
            "is_stale": effective_stale,
            "computed_at": snap.computed_at,
            "window_start": snap.window_start,
            "window_end": snap.window_end,
            "metrics_json": snap.metrics_json,
            "coverage_metadata": snap.coverage_metadata,
            "limitations": snap.limitations,
        }
        metrics = snap.metrics_json if isinstance(snap.metrics_json, dict) else {}
        if scope_name == "dex_aggregate":
            dex = metrics.get("dex_aggregate") if isinstance(metrics.get("dex_aggregate"), dict) else {}
            t24 = (
                metrics.get("observed_pool_trades", {}).get("window_24h", {})
                if isinstance(metrics.get("observed_pool_trades"), dict)
                else {}
            )
            for key in (
                "total_volume_24h_usd",
                "total_volume_1h_usd",
                "total_two_sided_liquidity_usd",
                "matched_liquidity_now_usd",
                "matched_liquidity_24h_usd",
                "matched_liquidity_change_pct",
                "buy_transaction_share",
                "buys_24h_count",
                "sells_24h_count",
                "total_txns_24h_count",
                "fresh_pools_observed_count",
                "active_monitored_eligible_pools_total",
                "matched_cohort_pool_count",
            ):
                if key in dex and dex[key] is not None:
                    flat_snap[key] = dex[key]
            for key in (
                "observed_trade_count",
                "provider_flagged_anomalous_trade_count",
                "smip_anomalous_trade_count",
                "smip_anomalous_volume_usd",
                "distinct_observed_tx_signers",
                "buy_volume_usd",
                "sell_volume_usd",
                "total_volume_usd",
                "buy_count",
                "sell_count",
            ):
                if key in t24 and t24[key] is not None:
                    flat_snap[key] = t24[key]
        elif scope_name == "network":
            tp = metrics.get("throughput") if isinstance(metrics.get("throughput"), dict) else {}
            ep = metrics.get("epoch_telemetry") if isinstance(metrics.get("epoch_telemetry"), dict) else {}
            for key in (
                "total_tps",
                "slots_per_second",
                "sample_count",
                "total_sample_period_secs",
                "total_transactions",
            ):
                if key in tp and tp[key] is not None:
                    flat_snap[key] = tp[key]
            for key in ("epoch", "epoch_progress_pct"):
                if key in ep and ep[key] is not None:
                    flat_snap[key] = ep[key]

        builder.add(
            evidence_type="onchain_activity_snapshot",
            source=snap.source_provider,
            record_id=str(snap.id),
            observed_at=snap.computed_at,
            ingested_at=snap.created_at,
            ingestion_run_id=None,
            raw_api_response_id=None,
            snapshot=flat_snap,
        )

    builder.gaps.append(
        "Tracked DEX activity covers monitored/eligible pools only (is_exhaustive=False); "
        "Solana network telemetry covers current RPC total TPS (including consensus votes) and epoch progress only; "
        "non-vote TPS, network-wide DAA, total transfer volume, and notable wallet transfers remain deferred."
    )


async def select_v2_evidence_package(
    session: AsyncSession,
    *,
    report_type: ReportType,
    scope: ReportScope | None = None,
    mint_address: str | None = None,
    pool_address: str | None = None,
    event_id: uuid.UUID | None = None,
    coverage_start_at: datetime | None = None,
    coverage_end_at: datetime | None = None,
    as_of: datetime | None = None,
) -> EvidencePackage:
    """Deterministically assemble a bounded V2 hierarchical EvidencePackage from PostgreSQL."""
    if report_type == "legacy_v1":
        return await select_evidence_package(
            session,
            scope=scope or "market",
            mint_address=mint_address,
            pool_address=pool_address,
            as_of=as_of,
        )

    template = get_report_template(report_type)
    effective_scope: ReportScope = scope or template.default_scope
    if effective_scope not in template.allowed_scopes:
        raise ValueError(
            f"Scope {effective_scope!r} is not allowed for report_type={report_type!r} "
            f"(allowed: {template.allowed_scopes})"
        )

    now = require_utc_datetime(as_of, field_name="as_of") if as_of is not None else datetime.now(timezone.utc)
    if coverage_start_at is not None and coverage_end_at is not None:
        win_start = require_utc_datetime(coverage_start_at, field_name="coverage_start_at")
        win_end = require_utc_datetime(coverage_end_at, field_name="coverage_end_at")
    else:
        win_start, win_end = compute_reporting_window(report_type, now=now)
    query_upper = max(now, win_end)

    builder = _EvidenceBuilder(checked_at=now)

    # Include factual bounded pool coverage disclosure on all V2 reports.
    try:
        cov = await coverage_repo.collect_pool_coverage(session, now_utc=now)
        if cov.coverage_note:
            builder.gaps.append(cov.coverage_note)
    except Exception:
        # Never fabricate coverage if unavailable; continue with observational evidence.
        pass

    # Asset- or pool-scoped V2 secondary reports (`price_movement`, `token_research`, pool `onchain_activity`).
    if effective_scope == "asset":
        if not mint_address:
            raise ValueError(f"mint_address is required for report_type={report_type!r} with scope='asset'")
        base_pkg = await _select_asset_evidence(session, builder, mint_address=mint_address)
        if base_pkg.asset_id is not None:
            builder.add_relation("covers_asset", asset_id=base_pkg.asset_id)
        if event_id is not None:
            ev = (
                await session.execute(select(IntelligenceEvent).where(IntelligenceEvent.id == event_id))
            ).scalar_one_or_none()
            if ev is not None:
                builder.add_relation("references_event", intelligence_event_id=ev.id)
        return builder.build_package(
            scope="asset",
            subject_label=base_pkg.subject_label,
            asset_id=base_pkg.asset_id,
            pool_id=None,
            report_type=report_type,
            coverage_start_at=win_start,
            coverage_end_at=win_end,
        )

    if effective_scope == "pool":
        if not pool_address:
            raise ValueError(f"pool_address is required for report_type={report_type!r} with scope='pool'")
        base_pkg = await _select_pool_evidence(session, builder, pool_address=pool_address)
        if base_pkg.pool_id is not None:
            builder.add_relation("covers_pool", pool_id=base_pkg.pool_id)
        if event_id is not None:
            ev = (
                await session.execute(select(IntelligenceEvent).where(IntelligenceEvent.id == event_id))
            ).scalar_one_or_none()
            if ev is not None:
                builder.add_relation("references_event", intelligence_event_id=ev.id)
        return builder.build_package(
            scope="pool",
            subject_label=base_pkg.subject_label,
            asset_id=None,
            pool_id=base_pkg.pool_id,
            report_type=report_type,
            coverage_start_at=win_start,
            coverage_end_at=win_end,
        )

    # Ecosystem-scoped V2 reports (Primary & Secondary).
    # 1. Primary reports synthesise persisted published secondary (and for weekly_review, daily) reports.
    if template.synthesises_secondary_reports:
        expected_periodic_by_primary: dict[str, tuple[str, ...]] = {
            "daily_brief": ("volume_anomalies", "liquidity_watch", "market_movers", "emerging_tokens"),
            "market_update_6h": ("volume_anomalies", "liquidity_watch", "market_movers"),
            "weekly_review": (
                "daily_brief",
                "volume_anomalies",
                "liquidity_watch",
                "market_movers",
                "emerging_tokens",
            ),
        }
        synth_types = (
            tuple(sorted(SECONDARY_REPORT_TYPES | {"daily_brief"}))
            if report_type == "weekly_review"
            else tuple(sorted(SECONDARY_REPORT_TYPES))
        )
        prior_reports = await _list_published_reports_for_synthesis(
            session,
            report_types=synth_types,
            window_start=win_start,
            window_end=query_upper,
            limit=15 if report_type == "weekly_review" else 12,
        )
        present_types = {sec.report_type for sec in prior_reports}
        expected_types = expected_periodic_by_primary.get(report_type, ())
        missing_expected = [rt for rt in expected_types if rt not in present_types]

        if not prior_reports:
            builder.gaps.append(
                f"No published secondary reports were available within reporting window "
                f"[{win_start.isoformat()}, {win_end.isoformat()}]"
                + (
                    f" (missing expected categories: {', '.join(missing_expected)}; "
                    f"withheld, failed, draft, or internal reports are excluded)."
                    if missing_expected
                    else "."
                )
            )
        elif missing_expected:
            builder.gaps.append(
                f"Partial secondary synthesis for reporting window "
                f"[{win_start.isoformat()}, {win_end.isoformat()}]: "
                f"no published reports were available for expected categories: "
                f"{', '.join(missing_expected)} (withheld, failed, draft, or internal reports are excluded)."
            )
        for sec in prior_reports:
            sec_json = sec.report_json if isinstance(sec.report_json, dict) else {}
            builder.add(
                evidence_type="ai_report",
                source="smip_editorial",
                record_id=str(sec.id),
                observed_at=sec.published_at or sec.generated_at,
                ingested_at=sec.generated_at,
                ingestion_run_id=None,
                raw_api_response_id=None,
                source_url=f"/reports/{sec.slug}" if sec.slug else None,
                snapshot={
                    "report_type": sec.report_type,
                    "slug": sec.slug,
                    "title": sec.title,
                    "executive_summary": sec_json.get("executive_summary"),
                    "confidence": sec_json.get("confidence"),
                    "coverage_start_at": sec.coverage_start_at,
                    "coverage_end_at": sec.coverage_end_at,
                    "published_at": sec.published_at,
                },
            )
            builder.add_relation("synthesises_report", related_report_id=sec.id)

    # 2. Relevant intelligence events within the reporting window.
    events = await _list_window_events(
        session,
        window_start=win_start,
        window_end=query_upper,
        event_types=template.relevant_event_types,
        limit=12,
    )
    if not events:
        builder.gaps.append(
            f"No qualifying deterministic intelligence events recorded for {report_type} in window."
        )
    event_asset_ids: list[uuid.UUID] = []
    event_pool_ids: list[uuid.UUID] = []
    for ev in events:
        _add_intelligence_event_evidence(builder, ev)
        if ev.asset_id is not None:
            event_asset_ids.append(ev.asset_id)
        if ev.pool_id is not None:
            event_pool_ids.append(ev.pool_id)

    # 3. Pool snapshots (prioritizing event-linked pools, emerging pools, or top monitored pools).
    pool_ids_to_include: list[uuid.UUID] = list(event_pool_ids)
    if report_type == "emerging_tokens":
        emerging_pools = list(
            (
                await session.execute(
                    select(Pool.id)
                    .where(
                        Pool.monitoring_status.in_(("probation", "eligible", "monitored")),
                        Pool.discovered_at >= win_start,
                    )
                    .order_by(desc(Pool.discovered_at))
                    .limit(8)
                )
            )
            .scalars()
            .all()
        )
        pool_ids_to_include.extend(emerging_pools)

    if len(pool_ids_to_include) < 8:
        monitored_pools = list(
            (
                await session.execute(
                    select(Pool.id)
                    .where(Pool.monitoring_status.in_(("monitored", "eligible", "probation")))
                    .order_by(
                        Pool.monitoring_tier.asc().nulls_last(),
                        desc(Pool.last_observed_at).nulls_last(),
                    )
                    .limit(8)
                )
            )
            .scalars()
            .all()
        )
        pool_ids_to_include.extend(monitored_pools)

    latest_pool_ts = await _add_pool_snapshots_for_ids(
        session, builder, pool_ids_to_include, limit=8
    )
    builder.check_freshness("pool_snapshots", latest_pool_ts, "pool snapshot")

    # 4. Aggregated token market snapshots (prioritizing event assets, movers, and watchlist assets).
    asset_ids_to_include: list[uuid.UUID] = list(event_asset_ids)
    if report_type == "market_movers":
        # Pick assets with largest absolute 24h price change from latest snapshots
        latest_snap_subq = (
            select(
                TokenMarketSnapshot.asset_id,
                func.max(TokenMarketSnapshot.observed_at).label("max_obs"),
            )
            .group_by(TokenMarketSnapshot.asset_id)
            .subquery()
        )
        mover_ids = list(
            (
                await session.execute(
                    select(TokenMarketSnapshot.asset_id)
                    .join(
                        latest_snap_subq,
                        (TokenMarketSnapshot.asset_id == latest_snap_subq.c.asset_id)
                        & (TokenMarketSnapshot.observed_at == latest_snap_subq.c.max_obs),
                    )
                    .order_by(
                        desc(func.abs(TokenMarketSnapshot.price_change_24h_pct)).nulls_last()
                    )
                    .limit(8)
                )
            )
            .scalars()
            .all()
        )
        asset_ids_to_include.extend(mover_ids)

    if len(asset_ids_to_include) < 8:
        active_assets, _ = await read_repo.list_assets(session, active_only=True, limit=8, offset=0)
        asset_ids_to_include.extend(a.id for a in active_assets)

    latest_mkt_ts = await _add_asset_snapshots_for_ids(
        session, builder, asset_ids_to_include, limit=8
    )
    builder.check_freshness("token_market_snapshots", latest_mkt_ts, "aggregated token market")

    # 5. External news items for primary ecosystem reports.
    if template.tier == "primary":
        news_rows = list(
            (
                await session.execute(
                    select(NewsItem)
                    .where(
                        (NewsItem.published_at >= win_start)
                        | (NewsItem.published_at.is_(None) & (NewsItem.ingested_at >= win_start))
                    )
                    .order_by(desc(NewsItem.published_at).nulls_last(), desc(NewsItem.id))
                    .limit(8)
                )
            )
            .scalars()
            .all()
        )
        for item in news_rows:
            builder.add(
                evidence_type="news_item",
                source=item.source,
                record_id=str(item.id),
                observed_at=item.published_at or item.ingested_at,
                ingested_at=item.ingested_at,
                ingestion_run_id=item.ingestion_run_id,
                raw_api_response_id=item.raw_api_response_id,
                source_url=item.url,
                snapshot={
                    "untrusted_provider_text": True,
                    "title": item.title,
                    "source_name": item.source_name,
                    "related_coin_ids": item.related_coin_ids,
                    "published_at": item.published_at,
                },
            )
            builder.add_relation("references_news", news_item_id=item.id)

    # 6. Persisted V2.5 Market Sentiment and On-Chain Activity snapshots (never recalculated here).
    await _add_v2_5_metrics_evidence(
        session,
        builder,
        report_type=report_type,
        now_utc=now,
    )

    subject_label = f"Solana Ecosystem — {report_type.replace('_', ' ').title()}"
    return builder.build_package(
        scope="ecosystem",
        subject_label=subject_label,
        asset_id=None,
        pool_id=None,
        report_type=report_type,
        coverage_start_at=win_start,
        coverage_end_at=win_end,
    )
