"""Deterministic, bounded evidence selector reading normalized PostgreSQL records.

Testable completely independently of Gemini. Never executes raw SQL or exposes
credentials, and explicitly records data gaps, staleness, WSOL supply caveats,
and holder subject_type distinctions.
"""

from datetime import datetime, timezone
from typing import Any
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ingestion.monitoring import DEFAULT_FRESHNESS_SLA_MINUTES
from backend.ingestion.normalizers.supply import WRAPPED_SOL_MINT
from backend.ingestion.serialization import to_jsonb_safe
from backend.ingestion.timestamps import require_utc_datetime
from backend.models.onchain import TokenHolderSnapshot
from backend.reporting.schemas import EvidenceItem, EvidencePackage, ReportScope
from backend.repositories import read as read_repo


class _EvidenceBuilder:
    def __init__(self, *, checked_at: datetime) -> None:
        self.checked_at = checked_at
        self.items: list[EvidenceItem] = []
        self.gaps: list[str] = []
        self.has_stale_data: bool = False
        self._counter = 0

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
