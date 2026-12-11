"""Deterministic intelligence engine orchestrating PostgreSQL queries, pure detectors, and idempotent event persistence."""

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.ingestion.runner import sanitize_text
from backend.intelligence.detectors import (
    CandlePoint,
    HolderPoint,
    MarketSnapshotPoint,
    PoolLiquidityPoint,
    TradePoint,
    detect_aggregated_price_movement,
    detect_anomalous_trades,
    detect_holder_concentration,
    detect_liquidity_shift,
    detect_orderflow_imbalance,
    detect_pool_volume_spike,
    detect_price_dislocation,
)
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectorOutcome, IntelligenceRunSummary
from backend.models.onchain import OhlcvCandle, PoolTrade, TokenHolderSnapshot
from backend.models.registry import Asset, Pool, TokenPool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.repositories.intelligence import insert_intelligence_event_idempotent


async def run_intelligence_detection(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    thresholds: IntelligenceThresholds | None = None,
) -> IntelligenceRunSummary:
    """Run all deterministic intelligence detectors over persisted PostgreSQL data."""
    cfg = thresholds or IntelligenceThresholds()
    outcomes: list[DetectorOutcome] = []
    errors: list[str] = []

    # Explicitly document Category F (pool concentration) as deferred
    outcomes.append(
        DetectorOutcome(
            detector_name="pool_concentration",
            status="skipped",
            observations_analyzed=0,
            skip_reason=(
                "deferred: requires multi-pool coverage per asset and per-side reserve USD "
                "breakdown to avoid double-counting pool liquidity"
            ),
        )
    )

    async with session_factory() as session:
        assets = list((await session.execute(select(Asset).where(Asset.is_active.is_(True)))).scalars().all())
        pools = list((await session.execute(select(Pool))).scalars().all())
        token_pools = list((await session.execute(select(TokenPool))).scalars().all())

        assets_by_id = {a.id: a for a in assets}
        pools_by_id = {p.id: p for p in pools}
        latest_market_by_asset: dict = {}

        # A. Aggregated token price movement & H. Holder concentration (per active asset)
        for asset in assets:
            label = asset.symbol or asset.mint_address[:8]
            try:
                mkt_rows = list(
                    (
                        await session.execute(
                            select(TokenMarketSnapshot)
                            .where(TokenMarketSnapshot.asset_id == asset.id)
                            .order_by(desc(TokenMarketSnapshot.observed_at))
                            .limit(200)
                        )
                    )
                    .scalars()
                    .all()
                )
                if mkt_rows:
                    latest_market_by_asset[asset.id] = mkt_rows[0]

                mkt_points = [
                    MarketSnapshotPoint(
                        snapshot_id=r.id,
                        raw_api_response_id=r.raw_api_response_id,
                        price_usd=r.aggregated_price_usd,
                        observed_at=r.observed_at,
                        source=r.source,
                    )
                    for r in mkt_rows
                ]
                outcomes.append(
                    detect_aggregated_price_movement(
                        asset_id=asset.id,
                        symbol=label,
                        snapshots=mkt_points,
                        thresholds=cfg,
                    )
                )
            except Exception as exc:
                errors.append(sanitize_text(f"aggregated_price_movement[{label}]: {type(exc).__name__}: {exc}"))

            try:
                holder_rows = list(
                    (
                        await session.execute(
                            select(TokenHolderSnapshot)
                            .where(TokenHolderSnapshot.asset_id == asset.id)
                            .order_by(desc(TokenHolderSnapshot.observed_at), TokenHolderSnapshot.rank)
                            .limit(100)
                        )
                    )
                    .scalars()
                    .all()
                )
                holder_points = [
                    HolderPoint(
                        snapshot_id=r.id,
                        raw_api_response_id=r.raw_api_response_id,
                        subject_type=r.subject_type,
                        subject_address=r.subject_address,
                        owner_address=r.owner_address,
                        rank=r.rank,
                        label=r.label,
                        pct_supply=r.pct_supply,
                        observed_at=r.observed_at,
                        source=r.source,
                    )
                    for r in holder_rows
                ]
                outcomes.append(
                    detect_holder_concentration(
                        asset_id=asset.id,
                        symbol=label,
                        holders=holder_points,
                        thresholds=cfg,
                    )
                )
            except Exception as exc:
                errors.append(sanitize_text(f"holder_concentration[{label}]: {type(exc).__name__}: {exc}"))

        # C. Pool volume spike, D. Liquidity shift, E. Orderflow imbalance, G. Anomalous trades (per pool)
        latest_pool_snap_by_pool: dict = {}
        for pool in pools:
            pname = pool.name or pool.pool_address[:8]
            try:
                ps_rows = list(
                    (
                        await session.execute(
                            select(PoolSnapshot)
                            .where(PoolSnapshot.pool_id == pool.id)
                            .order_by(desc(PoolSnapshot.observed_at))
                            .limit(50)
                        )
                    )
                    .scalars()
                    .all()
                )
                if ps_rows:
                    latest_pool_snap_by_pool[pool.id] = ps_rows[0]

                liq_points = [
                    PoolLiquidityPoint(
                        snapshot_id=r.id,
                        raw_api_response_id=r.raw_api_response_id,
                        liquidity_usd=r.pool_liquidity_usd,
                        observed_at=r.observed_at,
                        source=r.source,
                    )
                    for r in ps_rows
                ]
                outcomes.append(
                    detect_liquidity_shift(
                        pool_id=pool.id,
                        pool_name=pname,
                        snapshots=liq_points,
                        thresholds=cfg,
                    )
                )
            except Exception as exc:
                errors.append(sanitize_text(f"liquidity_shift[{pname}]: {type(exc).__name__}: {exc}"))

            try:
                candle_rows = list(
                    (
                        await session.execute(
                            select(OhlcvCandle)
                            .where(OhlcvCandle.pool_id == pool.id, OhlcvCandle.timeframe == "hour")
                            .order_by(desc(OhlcvCandle.open_time))
                            .limit(cfg.volume_spike_lookback_candles + 2)
                        )
                    )
                    .scalars()
                    .all()
                )
                candle_points = [
                    CandlePoint(
                        candle_id=c.id,
                        raw_api_response_id=c.raw_api_response_id,
                        open_time=c.open_time,
                        pool_volume_usd=c.pool_volume_usd,
                        source=c.source,
                    )
                    for c in candle_rows
                ]
                outcomes.append(
                    detect_pool_volume_spike(
                        pool_id=pool.id,
                        pool_name=pname,
                        candles=candle_points,
                        thresholds=cfg,
                    )
                )
            except Exception as exc:
                errors.append(sanitize_text(f"pool_volume_spike[{pname}]: {type(exc).__name__}: {exc}"))

            try:
                trade_rows = list(
                    (
                        await session.execute(
                            select(PoolTrade)
                            .where(PoolTrade.pool_id == pool.id)
                            .order_by(desc(PoolTrade.traded_at))
                            .limit(500)
                        )
                    )
                    .scalars()
                    .all()
                )
                trade_points = [
                    TradePoint(
                        trade_id=t.id,
                        external_trade_id=t.external_trade_id,
                        raw_api_response_id=t.raw_api_response_id,
                        kind=t.kind,
                        pool_volume_usd=t.pool_volume_usd,
                        is_anomalous=t.is_anomalous,
                        traded_at=t.traded_at,
                        source=t.source,
                    )
                    for t in trade_rows
                ]
                outcomes.append(
                    detect_orderflow_imbalance(
                        pool_id=pool.id,
                        pool_name=pname,
                        trades=trade_points,
                        thresholds=cfg,
                    )
                )
                outcomes.append(
                    detect_anomalous_trades(
                        pool_id=pool.id,
                        pool_name=pname,
                        trades=trade_points,
                        thresholds=cfg,
                    )
                )
            except Exception as exc:
                errors.append(sanitize_text(f"trades[{pname}]: {type(exc).__name__}: {exc}"))

        # B. Pool-vs-market price dislocation (per token_pool pair)
        for tp in token_pools:
            asset = assets_by_id.get(tp.asset_id)
            pool = pools_by_id.get(tp.pool_id)
            if asset is None or pool is None:
                continue
            label = asset.symbol or asset.mint_address[:8]
            pname = pool.name or pool.pool_address[:8]
            pool_snap = latest_pool_snap_by_pool.get(pool.id)
            mkt_snap = latest_market_by_asset.get(asset.id)
            if pool_snap is None or mkt_snap is None:
                outcomes.append(
                    DetectorOutcome(
                        detector_name=f"price_dislocation[{label}@{pname}]",
                        status="skipped",
                        observations_analyzed=0,
                        skip_reason="missing_snapshot: requires both pool_snapshot and token_market_snapshot",
                    )
                )
                continue
            try:
                outcomes.append(
                    detect_price_dislocation(
                        asset_id=asset.id,
                        symbol=label,
                        pool_id=pool.id,
                        pool_name=pname,
                        token_position=tp.token_position,
                        pool_snapshot_id=pool_snap.id,
                        pool_raw_api_response_id=pool_snap.raw_api_response_id,
                        pool_base_price_usd=pool_snap.pool_base_price_usd,
                        pool_quote_price_usd=pool_snap.pool_quote_price_usd,
                        pool_liquidity_usd=pool_snap.pool_liquidity_usd,
                        pool_observed_at=pool_snap.observed_at,
                        pool_source=pool_snap.source,
                        market_snapshot_id=mkt_snap.id,
                        market_raw_api_response_id=mkt_snap.raw_api_response_id,
                        market_price_usd=mkt_snap.aggregated_price_usd,
                        market_observed_at=mkt_snap.observed_at,
                        market_source=mkt_snap.source,
                        thresholds=cfg,
                    )
                )
            except Exception as exc:
                errors.append(sanitize_text(f"price_dislocation[{label}@{pname}]: {type(exc).__name__}: {exc}"))

    # Persist detected events idempotently (ON CONFLICT DO NOTHING)
    events_created = 0
    events_deduplicated = 0
    created_event_ids: list = []
    all_events = [ev for outcome in outcomes for ev in outcome.events]
    if all_events:
        async with session_factory() as session:
            for ev in all_events:
                inserted_id, created = await insert_intelligence_event_idempotent(session, ev)
                if created:
                    events_created += 1
                    if inserted_id is not None:
                        created_event_ids.append(inserted_id)
                else:
                    events_deduplicated += 1
            await session.commit()

    total_obs = sum(o.observations_analyzed for o in outcomes)
    skipped = tuple(
        (o.detector_name, o.skip_reason or "skipped")
        for o in outcomes
        if o.status == "skipped"
    )

    return IntelligenceRunSummary(
        observations_analyzed=total_obs,
        events_created=events_created,
        events_deduplicated=events_deduplicated,
        skipped_detectors=skipped,
        errors=tuple(errors),
        created_event_ids=tuple(created_event_ids),
    )
