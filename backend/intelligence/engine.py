"""Deterministic intelligence engine orchestrating PostgreSQL queries, pure detectors, and idempotent event persistence."""

from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from typing import Any
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.ingestion.runner import sanitize_text
from backend.ingestion.timestamps import parse_utc_timestamp
from backend.intelligence.detectors import (
    CandlePoint,
    HolderPoint,
    MarketSnapshotPoint,
    PoolLiquidityPoint,
    PoolVolumeSnapshotPoint,
    ProbationPoolObservation,
    TrackedPoolObservation,
    TradePoint,
    detect_aggregated_price_movement,
    detect_anomalous_trades,
    detect_emerging_pool_activity,
    detect_holder_concentration,
    detect_liquidity_shift,
    detect_orderflow_imbalance,
    detect_pool_snapshot_volume_anomaly,
    detect_pool_volume_spike,
    detect_price_dislocation,
    detect_token_multi_pool_activity,
    detect_tracked_pool_liquidity_comparison,
    detect_tracked_pool_price_divergence,
)
from backend.intelligence.scoring import (
    ScoringInputs,
    build_event_group_key,
    score_detected_event,
)
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.intelligence.types import DetectedEvent, DetectorOutcome, IntelligenceRunSummary
from backend.models.onchain import OhlcvCandle, PoolTrade, TokenHolderSnapshot
from backend.models.registry import Asset, Pool, TokenPool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.repositories.intelligence import insert_intelligence_event_idempotent

# Routine pool-scoped anomaly detectors operate ONLY on pools that have passed
# eligibility checks (`eligible` or `monitored`). `probation` pools are reserved
# for the dedicated emerging-pool detector (Checkpoint 2); `discovered`, `inactive`,
# and `excluded` pools are outside routine pool monitoring.
ROUTINE_DETECTION_POOL_STATUSES: tuple[str, ...] = ("eligible", "monitored")


def _as_decimal(val: Any) -> Decimal | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val if val.is_finite() else None
    try:
        dec = Decimal(str(val))
        return dec if dec.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _extract_threshold_ratio(ev: DetectedEvent, cfg: IntelligenceThresholds) -> Decimal | None:
    m = ev.metrics
    et = ev.event_type
    if et.startswith("aggregated_price_move_"):
        ret = _as_decimal(m.get("return_pct"))
        horizon = et.rsplit("_", 1)[-1]
        thresh = {
            "1h": cfg.price_move_1h_warning_pct,
            "24h": cfg.price_move_24h_warning_pct,
            "7d": cfg.price_move_7d_warning_pct,
        }.get(horizon)
        if ret is not None and thresh and thresh > 0:
            return abs(ret) / thresh
    elif et == "aggregated_volatility_spike":
        std = _as_decimal(m.get("log_return_std"))
        if std is not None and cfg.volatility_warning_log_std > 0:
            return abs(std) / cfg.volatility_warning_log_std
    elif et == "price_dislocation":
        diff = _as_decimal(m.get("pct_diff"))
        if diff is not None and cfg.dislocation_warning_pct > 0:
            return abs(diff) / cfg.dislocation_warning_pct
    elif et == "pool_volume_spike":
        ratio = _as_decimal(m.get("spike_ratio"))
        if ratio is not None and cfg.volume_spike_warning_ratio > 0:
            return abs(ratio) / cfg.volume_spike_warning_ratio
    elif et == "liquidity_shift":
        pct = _as_decimal(m.get("pct_change"))
        if pct is not None and cfg.liquidity_shift_warning_pct > 0:
            return abs(pct) / cfg.liquidity_shift_warning_pct
    elif et == "orderflow_imbalance":
        imb = _as_decimal(m.get("imbalance"))
        if imb is not None and cfg.orderflow_warning_imbalance > 0:
            return abs(imb) / cfg.orderflow_warning_imbalance
    elif et == "anomalous_trade":
        vol = _as_decimal(m.get("pool_volume_usd"))
        if vol is not None and cfg.anomalous_trade_abs_warning_usd > 0:
            return abs(vol) / cfg.anomalous_trade_abs_warning_usd
    elif et == "unclassified_holder_concentration":
        pct = _as_decimal(m.get("top_n_pct_supply"))
        if pct is not None and cfg.holder_unclassified_warning_pct > 0:
            return abs(pct) / cfg.holder_unclassified_warning_pct
    elif et == "pool_snapshot_volume_spike":
        ratio = _as_decimal(m.get("spike_ratio"))
        if ratio is not None and cfg.snapshot_volume_warning_ratio > 0:
            return abs(ratio) / cfg.snapshot_volume_warning_ratio
    elif et == "emerging_pool_activity":
        liq = _as_decimal(m.get("pool_liquidity_usd"))
        vol = _as_decimal(m.get("pool_volume_24h_usd"))
        if (
            liq is not None
            and vol is not None
            and cfg.emerging_pool_min_liquidity_usd > 0
            and cfg.emerging_pool_min_volume_24h_usd > 0
        ):
            return min(
                liq / cfg.emerging_pool_min_liquidity_usd,
                vol / cfg.emerging_pool_min_volume_24h_usd,
            )
    elif et == "tracked_pool_price_divergence":
        spread = _as_decimal(m.get("spread_pct"))
        if spread is not None and cfg.cross_pool_price_warning_pct > 0:
            return abs(spread) / cfg.cross_pool_price_warning_pct
    elif et == "tracked_pool_liquidity_comparison":
        ratio = _as_decimal(m.get("largest_to_smallest_ratio"))
        if ratio is not None and cfg.cross_pool_liquidity_dominance_warning_ratio > 0:
            return abs(ratio) / cfg.cross_pool_liquidity_dominance_warning_ratio
    elif et == "token_multi_pool_activity":
        disp = _as_decimal(m.get("price_dispersion_pct"))
        if disp is not None and cfg.token_aggregate_warning_dispersion_pct > 0:
            return abs(disp) / cfg.token_aggregate_warning_dispersion_pct
    return None


def _extract_observation_window(ev: DetectedEvent) -> tuple[datetime | None, datetime | None]:
    m = ev.metrics
    end = ev.detected_at
    for start_key in ("prior_observed_at", "window_start", "earliest_observed_at"):
        raw = m.get(start_key)
        if raw is not None:
            try:
                start = parse_utc_timestamp(raw, field_name=start_key)
                if start <= end:
                    return start, end
            except ValueError:
                pass
    et = ev.event_type
    if et.endswith("_1h") or et == "orderflow_imbalance" or et == "pool_volume_spike":
        return end - timedelta(hours=1), end
    if et.endswith("_24h"):
        return end - timedelta(hours=24), end
    if et.endswith("_7d"):
        return end - timedelta(days=7), end
    return end, end


def _enrich_detected_event(
    ev: DetectedEvent,
    *,
    cfg: IntelligenceThresholds,
    pool_snap: PoolSnapshot | None = None,
    mkt_snap: TokenMarketSnapshot | None = None,
) -> DetectedEvent:
    """Attach deterministic significance score, canonical tier, grouping key, window, and confidence metadata."""
    liquidity_usd = (
        pool_snap.pool_liquidity_usd
        if pool_snap is not None
        else _as_decimal(
            ev.metrics.get("current_liquidity_usd")
            or ev.metrics.get("pool_liquidity_usd")
            or ev.metrics.get("combined_liquidity_usd")
        )
    )
    volume_usd = (
        pool_snap.pool_volume_24h_usd
        if pool_snap is not None
        else (
            mkt_snap.aggregated_volume_24h_usd
            if mkt_snap is not None
            else _as_decimal(
                ev.metrics.get("combined_volume_24h_usd")
                or ev.metrics.get("pool_volume_24h_usd")
                or ev.metrics.get("total_volume_usd")
                or ev.metrics.get("current_volume_usd")
                or ev.metrics.get("pool_volume_usd")
            )
        )
    )
    threshold_ratio = _extract_threshold_ratio(ev, cfg)
    present_fields = sum(1 for v in (threshold_ratio, liquidity_usd, volume_usd) if v is not None)
    completeness = (Decimal(1 + present_fields) / Decimal(4)).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_EVEN
    )

    def _usd_data_state(val: Decimal | None) -> str:
        if val is None:
            return "missing"
        if val == Decimal("0"):
            return "zero"
        return "positive" if val > Decimal("0") else "non_positive"

    assessment = score_detected_event(
        ScoringInputs(
            severity=ev.severity,
            threshold_ratio=threshold_ratio,
            liquidity_usd=liquidity_usd,
            volume_usd=volume_usd,
            evidence_completeness=completeness,
            is_stale=False,
            has_sufficient_history=True,
        )
    )
    win_start, win_end = _extract_observation_window(ev)
    group_key = build_event_group_key(
        event_type=ev.event_type,
        detected_at=ev.detected_at,
        asset_id=ev.asset_id,
        pool_id=ev.pool_id,
    )
    confidence_meta = {
        **ev.confidence_meta,
        "evidence_completeness": str(completeness),
        "threshold_ratio": str(threshold_ratio) if threshold_ratio is not None else None,
        "has_liquidity_context": liquidity_usd is not None,
        "has_volume_context": volume_usd is not None,
        "liquidity_data_state": _usd_data_state(liquidity_usd),
        "volume_data_state": _usd_data_state(volume_usd),
        "score_breakdown": {
            "severity_points": str(assessment.severity_points),
            "excess_points": str(assessment.excess_points),
            "depth_points": str(assessment.depth_points),
            "completeness_points": str(assessment.completeness_points),
            "quality_penalty": str(assessment.quality_penalty),
            "cap_applied": assessment.cap_applied,
        },
    }
    return replace(
        ev,
        significance_score=assessment.score,
        significance_tier=assessment.tier,
        rule_version=ev.rule_version or "v1",
        observation_window_start=ev.observation_window_start or win_start,
        observation_window_end=ev.observation_window_end or win_end,
        event_group_key=ev.event_group_key or group_key,
        confidence_meta=confidence_meta,
    )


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
        # Token-level V1 detectors continue to operate over all active assets unchanged.
        assets = list((await session.execute(select(Asset).where(Asset.is_active.is_(True)))).scalars().all())
        # Routine pool-scoped detectors operate ONLY on `eligible` and `monitored` pools.
        # `probation`, `discovered`, `inactive`, and `excluded` pools are excluded from routine detection.
        pools = list(
            (
                await session.execute(
                    select(Pool).where(Pool.monitoring_status.in_(ROUTINE_DETECTION_POOL_STATUSES))
                )
            )
            .scalars()
            .all()
        )
        eligible_pool_ids = {p.id for p in pools}
        token_pools = (
            list(
                (
                    await session.execute(
                        select(TokenPool).where(TokenPool.pool_id.in_(eligible_pool_ids))
                    )
                )
                .scalars()
                .all()
            )
            if eligible_pool_ids
            else []
        )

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
                vol_outcome = detect_pool_volume_spike(
                    pool_id=pool.id,
                    pool_name=pname,
                    candles=candle_points,
                    thresholds=cfg,
                )
                outcomes.append(vol_outcome)

                # Snapshot-based volume fallback runs ONLY when OHLCV history is insufficient,
                # preventing duplicate volume anomaly events for the same pool and window.
                if vol_outcome.status != "ok":
                    vol_snap_points = [
                        PoolVolumeSnapshotPoint(
                            snapshot_id=r.id,
                            raw_api_response_id=r.raw_api_response_id,
                            volume_1h_usd=r.pool_volume_1h_usd,
                            liquidity_usd=r.pool_liquidity_usd,
                            observed_at=r.observed_at,
                            source=r.source,
                        )
                        for r in ps_rows
                    ]
                    outcomes.append(
                        detect_pool_snapshot_volume_anomaly(
                            pool_id=pool.id,
                            pool_name=pname,
                            snapshots=vol_snap_points,
                            thresholds=cfg,
                            now_utc=datetime.now(timezone.utc),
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

        # J. Emerging / probation pool lightweight detection (strictly probation pools only; no OHLCV/trades).
        probation_pools = list(
            (
                await session.execute(
                    select(Pool).where(Pool.monitoring_status == "probation")
                )
            )
            .scalars()
            .all()
        )
        if probation_pools:
            prob_pool_ids = [p.id for p in probation_pools]
            prob_base_links = list(
                (
                    await session.execute(
                        select(TokenPool).where(
                            TokenPool.pool_id.in_(prob_pool_ids),
                            TokenPool.token_position == 0,
                        )
                    )
                )
                .scalars()
                .all()
            )
            prob_base_by_pool = {tp.pool_id: tp.asset_id for tp in prob_base_links}
            now_utc = datetime.now(timezone.utc)
            for prob_pool in probation_pools:
                pname = prob_pool.name or prob_pool.pool_address[:8]
                try:
                    latest_prob_snap = (
                        await session.execute(
                            select(PoolSnapshot)
                            .where(PoolSnapshot.pool_id == prob_pool.id)
                            .order_by(desc(PoolSnapshot.observed_at))
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if latest_prob_snap is not None:
                        latest_pool_snap_by_pool[prob_pool.id] = latest_prob_snap
                    obs = ProbationPoolObservation(
                        pool_id=prob_pool.id,
                        pool_address=prob_pool.pool_address,
                        pool_name=pname,
                        base_asset_id=prob_base_by_pool.get(prob_pool.id),
                        discovery_source=prob_pool.discovery_source,
                        discovered_at=prob_pool.discovered_at,
                        probation_started_at=prob_pool.probation_started_at,
                        probation_expires_at=prob_pool.probation_expires_at,
                        probation_observation_count=prob_pool.probation_observation_count,
                        liquidity_usd=latest_prob_snap.pool_liquidity_usd if latest_prob_snap else None,
                        volume_24h_usd=latest_prob_snap.pool_volume_24h_usd if latest_prob_snap else None,
                        buys_24h=latest_prob_snap.buys_24h if latest_prob_snap else None,
                        sells_24h=latest_prob_snap.sells_24h if latest_prob_snap else None,
                        observed_at=latest_prob_snap.observed_at if latest_prob_snap else None,
                        snapshot_id=latest_prob_snap.id if latest_prob_snap else None,
                        raw_api_response_id=(
                            latest_prob_snap.raw_api_response_id if latest_prob_snap else None
                        ),
                        source=latest_prob_snap.source if latest_prob_snap else None,
                    )
                    outcomes.append(
                        detect_emerging_pool_activity(obs=obs, thresholds=cfg, now_utc=now_utc)
                    )
                except Exception as exc:
                    errors.append(
                        sanitize_text(f"emerging_pool_activity[{pname}]: {type(exc).__name__}: {exc}")
                    )

        # K & L. Cross-pool divergence & token-level multi-pool aggregation (eligible/monitored pools only).
        base_by_pool: dict = {}
        quote_by_pool: dict = {}
        for tp in token_pools:
            if tp.token_position == 0:
                base_by_pool[tp.pool_id] = tp.asset_id
            elif tp.token_position == 1:
                quote_by_pool[tp.pool_id] = tp.asset_id

        obs_by_base_asset: dict = defaultdict(list)
        for pool in pools:
            snap = latest_pool_snap_by_pool.get(pool.id)
            base_aid = base_by_pool.get(pool.id)
            if snap is None or base_aid is None:
                continue
            quote_aid = quote_by_pool.get(pool.id)
            quote_asset = assets_by_id.get(quote_aid) if quote_aid is not None else None
            obs_by_base_asset[base_aid].append(
                TrackedPoolObservation(
                    pool_id=pool.id,
                    pool_address=pool.pool_address,
                    pool_name=pool.name or pool.pool_address[:8],
                    dex_slug=None,
                    base_asset_id=base_aid,
                    quote_asset_id=quote_aid,
                    quote_symbol=quote_asset.symbol if quote_asset is not None else None,
                    base_price_usd=snap.pool_base_price_usd,
                    liquidity_usd=snap.pool_liquidity_usd,
                    volume_24h_usd=snap.pool_volume_24h_usd,
                    observed_at=snap.observed_at,
                    snapshot_id=snap.id,
                    raw_api_response_id=snap.raw_api_response_id,
                    source=snap.source,
                )
            )

        for base_aid, pool_obs_list in obs_by_base_asset.items():
            if len(pool_obs_list) < 2:
                continue
            asset = assets_by_id.get(base_aid)
            label = (asset.symbol or asset.mint_address[:8]) if asset is not None else str(base_aid)[:8]
            try:
                outcomes.append(
                    detect_tracked_pool_price_divergence(
                        asset_id=base_aid,
                        symbol=label,
                        observations=pool_obs_list,
                        thresholds=cfg,
                    )
                )
                outcomes.append(
                    detect_tracked_pool_liquidity_comparison(
                        asset_id=base_aid,
                        symbol=label,
                        observations=pool_obs_list,
                        thresholds=cfg,
                    )
                )
                outcomes.append(
                    detect_token_multi_pool_activity(
                        asset_id=base_aid,
                        symbol=label,
                        observations=pool_obs_list,
                        thresholds=cfg,
                    )
                )
            except Exception as exc:
                errors.append(sanitize_text(f"cross_pool[{label}]: {type(exc).__name__}: {exc}"))

    # Enrich and persist detected events idempotently (ON CONFLICT DO NOTHING)
    events_created = 0
    events_deduplicated = 0
    created_event_ids: list = []
    all_events = [
        _enrich_detected_event(
            ev,
            cfg=cfg,
            pool_snap=latest_pool_snap_by_pool.get(ev.pool_id) if ev.pool_id is not None else None,
            mkt_snap=latest_market_by_asset.get(ev.asset_id) if ev.asset_id is not None else None,
        )
        for outcome in outcomes
        for ev in outcome.events
    ]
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
