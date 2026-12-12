"""Focused unit and PostgreSQL integration tests for V2.2 Checkpoint 2 (Expanded Intelligence Engine)."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid
import httpx
import pytest
from sqlalchemy import delete, select

from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.intelligence.detectors import (
    PoolLiquidityPoint,
    PoolVolumeSnapshotPoint,
    ProbationPoolObservation,
    TrackedPoolObservation,
    aggregate_token_tracked_pools,
    detect_emerging_pool_activity,
    detect_liquidity_shift,
    detect_pool_snapshot_volume_anomaly,
    detect_token_multi_pool_activity,
    detect_tracked_pool_liquidity_comparison,
    detect_tracked_pool_price_divergence,
)
from backend.intelligence.engine import run_intelligence_detection
from backend.intelligence.thresholds import IntelligenceThresholds
from backend.main import create_app
from backend.models.intelligence import IntelligenceEvent
from backend.models.registry import Asset, Pool
from backend.repositories.registry import link_token_pool, upsert_asset, upsert_dex, upsert_pool
from backend.repositories.snapshots import upsert_pool_snapshot

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
JUP_MINT = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
POOL_A_ADDR = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"
POOL_B_ADDR = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
POOL_PROB_ADDR = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"


# ---------------------------------------------------------------------------
# 1. Snapshot Volume Fallback Unit Tests
# ---------------------------------------------------------------------------


def test_snapshot_volume_fallback_baseline_freshness_and_insufficient_history() -> None:
    cfg = IntelligenceThresholds()
    pool_id = uuid.uuid4()
    now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)

    # Insufficient history (< 7 snapshots) -> skipped cleanly.
    few = [
        PoolVolumeSnapshotPoint(i, i, Decimal("5000"), Decimal("50000"), now - timedelta(hours=3 - i), "onchain")
        for i in range(3)
    ]
    res_few = detect_pool_snapshot_volume_anomaly(
        pool_id=pool_id, pool_name="JUP/USDC", snapshots=few, thresholds=cfg, now_utc=now
    )
    assert res_few.status == "skipped"
    assert "insufficient_history" in (res_few.skip_reason or "")

    # Stale latest observation -> skipped cleanly.
    stale_snaps = [
        PoolVolumeSnapshotPoint(
            i, i, Decimal("5000"), Decimal("50000"), now - timedelta(hours=10 - i), "onchain"
        )
        for i in range(7)
    ]
    res_stale = detect_pool_snapshot_volume_anomaly(
        pool_id=pool_id, pool_name="JUP/USDC", snapshots=stale_snaps, thresholds=cfg, now_utc=now
    )
    assert res_stale.status == "skipped"
    assert "stale_observation" in (res_stale.skip_reason or "")

    # Valid spike (6 prior @ $5k median, latest @ $40k = 8x -> critical, rule_version='v2.2').
    snaps = [
        PoolVolumeSnapshotPoint(
            i, i, Decimal("5000"), Decimal("80000"), now - timedelta(minutes=15 * (6 - i)), "onchain"
        )
        for i in range(6)
    ]
    snaps.append(
        PoolVolumeSnapshotPoint(99, 99, Decimal("40000"), Decimal("80000"), now - timedelta(minutes=5), "onchain")
    )
    res_ok = detect_pool_snapshot_volume_anomaly(
        pool_id=pool_id, pool_name="JUP/USDC", snapshots=snaps, thresholds=cfg, now_utc=now
    )
    assert res_ok.status == "ok"
    assert len(res_ok.events) == 1
    ev = res_ok.events[0]
    assert ev.event_type == "pool_snapshot_volume_spike"
    assert ev.severity == "critical"
    assert ev.rule_version == "v2.2"
    assert ev.metrics["spike_ratio"] == Decimal("8.00000000")
    assert ev.metrics["baseline_median_volume_usd"] == Decimal("5000")


# ---------------------------------------------------------------------------
# 2. Liquidity Increase & Withdrawal Explicit Scope Unit Test
# ---------------------------------------------------------------------------


def test_liquidity_shift_distinguishes_increase_and_withdrawal_with_two_sided_scope() -> None:
    cfg = IntelligenceThresholds()
    pool_id = uuid.uuid4()
    t0 = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)
    t1 = t0 + timedelta(minutes=30)

    # Withdrawal (-40%, -$80k)
    drop = detect_liquidity_shift(
        pool_id=pool_id,
        pool_name="JUP/USDC",
        snapshots=[
            PoolLiquidityPoint(1, 1, Decimal("200000"), t0, "onchain"),
            PoolLiquidityPoint(2, 2, Decimal("120000"), t1, "onchain"),
        ],
        thresholds=cfg,
    )
    assert len(drop.events) == 1
    assert drop.events[0].metrics["direction"] == "withdrawal"
    assert drop.events[0].metrics["metric_scope"] == "total_two_sided_pool_reserve_usd"
    assert drop.events[0].rule_version == "v1"

    # Increase (+35%, +$70k)
    surge = detect_liquidity_shift(
        pool_id=pool_id,
        pool_name="JUP/USDC",
        snapshots=[
            PoolLiquidityPoint(3, 3, Decimal("200000"), t0, "onchain"),
            PoolLiquidityPoint(4, 4, Decimal("270000"), t1, "onchain"),
        ],
        thresholds=cfg,
    )
    assert len(surge.events) == 1
    assert surge.events[0].metrics["direction"] == "increase"


# ---------------------------------------------------------------------------
# 3. Emerging Probation Pool Unit Tests
# ---------------------------------------------------------------------------


def test_emerging_pool_activity_probation_guards_and_detection() -> None:
    cfg = IntelligenceThresholds()
    now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
    pid = uuid.uuid4()
    aid = uuid.uuid4()

    # Insufficient probation observations (1 < 2) -> skipped.
    low_obs = ProbationPoolObservation(
        pool_id=pid,
        pool_address=POOL_PROB_ADDR,
        pool_name="NEW / USDC",
        base_asset_id=aid,
        discovery_source="geckoterminal_new_pools",
        discovered_at=now - timedelta(hours=3),
        probation_started_at=now - timedelta(hours=3),
        probation_expires_at=now + timedelta(hours=45),
        probation_observation_count=1,
        liquidity_usd=Decimal("60000"),
        volume_24h_usd=Decimal("50000"),
        buys_24h=40,
        sells_24h=20,
        observed_at=now - timedelta(minutes=5),
        snapshot_id=10,
        raw_api_response_id=100,
        source="onchain",
    )
    assert detect_emerging_pool_activity(obs=low_obs, thresholds=cfg, now_utc=now).status == "skipped"

    # Expired probation -> skipped.
    expired = replace(
        low_obs,
        probation_observation_count=3,
        probation_expires_at=now - timedelta(minutes=1),
    )
    assert detect_emerging_pool_activity(obs=expired, thresholds=cfg, now_utc=now).status == "skipped"

    # Valid qualifying probation pool -> emits emerging_pool_activity (rule_version='v2.2').
    valid = replace(low_obs, probation_observation_count=3)
    out = detect_emerging_pool_activity(obs=valid, thresholds=cfg, now_utc=now)
    assert out.status == "ok"
    assert len(out.events) == 1
    ev = out.events[0]
    assert ev.event_type == "emerging_pool_activity"
    assert ev.rule_version == "v2.2"
    assert ev.pool_id == pid
    assert ev.asset_id == aid
    assert ev.confidence_meta["lifecycle_scope"] == "probation_lightweight_only"
    assert ev.confidence_meta["has_deep_detail_history"] is False


# ---------------------------------------------------------------------------
# 4. Cross-Pool Divergence & Token-Level Aggregation Unit Tests
# ---------------------------------------------------------------------------


def test_cross_pool_price_divergence_rejects_incompatible_quotes_and_stale_skew() -> None:
    cfg = IntelligenceThresholds()
    now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
    jup_id = uuid.uuid4()
    usdc_id = uuid.uuid4()
    sol_id = uuid.uuid4()
    p1 = uuid.uuid4()
    p2 = uuid.uuid4()

    # Different quote assets (USDC vs SOL) -> must NOT compare across incompatible quotes.
    incompat = [
        TrackedPoolObservation(p1, POOL_A_ADDR, "JUP/USDC", "raydium", jup_id, usdc_id, "USDC", Decimal("1.00"), Decimal("200000"), Decimal("100000"), now, 1, 1, "onchain"),
        TrackedPoolObservation(p2, POOL_B_ADDR, "JUP/SOL", "orca", jup_id, sol_id, "SOL", Decimal("1.20"), Decimal("200000"), Decimal("100000"), now, 2, 2, "onchain"),
    ]
    res_incompat = detect_tracked_pool_price_divergence(
        asset_id=jup_id, symbol="JUP", observations=incompat, thresholds=cfg
    )
    assert res_incompat.status == "skipped"
    assert "insufficient_comparable_pools" in (res_incompat.skip_reason or "")

    # Same quote asset (USDC) with 6% spread -> critical tracked_pool_price_divergence.
    same_pair = [
        TrackedPoolObservation(p1, POOL_A_ADDR, "JUP/USDC Raydium", "raydium", jup_id, usdc_id, "USDC", Decimal("1.00"), Decimal("200000"), Decimal("100000"), now, 1, 1, "onchain"),
        TrackedPoolObservation(p2, POOL_B_ADDR, "JUP/USDC Orca", "orca", jup_id, usdc_id, "USDC", Decimal("1.06"), Decimal("150000"), Decimal("80000"), now - timedelta(seconds=60), 2, 2, "onchain"),
    ]
    res_div = detect_tracked_pool_price_divergence(
        asset_id=jup_id, symbol="JUP", observations=same_pair, thresholds=cfg
    )
    assert res_div.status == "ok"
    assert len(res_div.events) == 1
    ev = res_div.events[0]
    assert ev.event_type == "tracked_pool_price_divergence"
    assert ev.asset_id == jup_id
    assert ev.pool_id is None
    assert ev.severity == "critical"
    assert ev.rule_version == "v2.2"
    assert ev.confidence_meta["exhaustive_market_coverage"] is False


def test_token_aggregation_deduplicates_pools_and_computes_exact_decimal_metrics() -> None:
    cfg = IntelligenceThresholds()
    now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
    jup_id = uuid.uuid4()
    usdc_id = uuid.uuid4()
    p1 = uuid.uuid4()
    p2 = uuid.uuid4()

    # Pass TWO snapshots for p1 + ONE for p2 -> p1 must NOT be double-counted!
    obs = [
        TrackedPoolObservation(p1, POOL_A_ADDR, "JUP/USDC R", "raydium", jup_id, usdc_id, "USDC", Decimal("1.00"), Decimal("400000"), Decimal("200000"), now - timedelta(minutes=5), 1, 1, "onchain"),
        TrackedPoolObservation(p1, POOL_A_ADDR, "JUP/USDC R", "raydium", jup_id, usdc_id, "USDC", Decimal("1.02"), Decimal("500000"), Decimal("300000"), now, 2, 2, "onchain"),
        TrackedPoolObservation(p2, POOL_B_ADDR, "JUP/USDC O", "orca", jup_id, usdc_id, "USDC", Decimal("1.08"), Decimal("100000"), Decimal("100000"), now - timedelta(seconds=30), 3, 3, "onchain"),
    ]
    agg = aggregate_token_tracked_pools(asset_id=jup_id, symbol="JUP", observations=obs)
    assert agg is not None
    assert agg.tracked_pool_count == 2
    assert agg.combined_liquidity_usd == Decimal("600000")  # 500k (latest p1) + 100k (p2), NOT 1M!
    assert agg.combined_volume_24h_usd == Decimal("400000")  # 300k + 100k
    assert agg.volume_24h_weighted_spot_price_usd == Decimal("1.03500000")  # (1.02*300k + 1.08*100k)/400k
    assert agg.dispersion_quote_asset_id == usdc_id
    assert agg.dispersion_pool_count == 2
    assert agg.excluded_stale_pool_count == 0

    # Stale observation (> max_skew_seconds) is excluded rather than inflating combined totals.
    p3 = uuid.uuid4()
    obs_with_stale = [
        *obs,
        TrackedPoolObservation(p3, POOL_PROB_ADDR, "JUP/USDC Stale", "meteora", jup_id, usdc_id, "USDC", Decimal("1.50"), Decimal("900000"), Decimal("900000"), now - timedelta(hours=3), 4, 4, "onchain"),
    ]
    agg_fresh = aggregate_token_tracked_pools(asset_id=jup_id, symbol="JUP", observations=obs_with_stale)
    assert agg_fresh is not None
    assert agg_fresh.tracked_pool_count == 2
    assert agg_fresh.excluded_stale_pool_count == 1
    assert agg_fresh.combined_liquidity_usd == Decimal("600000")

    # Incompatible quote assets (1 USDC + 1 SOL) -> price_dispersion_pct must be None (not computed across quotes).
    sol_id = uuid.uuid4()
    obs_incompat_quotes = [
        TrackedPoolObservation(p1, POOL_A_ADDR, "JUP/USDC", "raydium", jup_id, usdc_id, "USDC", Decimal("1.00"), Decimal("200000"), Decimal("100000"), now, 1, 1, "onchain"),
        TrackedPoolObservation(p2, POOL_B_ADDR, "JUP/SOL", "orca", jup_id, sol_id, "SOL", Decimal("1.15"), Decimal("200000"), Decimal("100000"), now, 2, 2, "onchain"),
    ]
    agg_incompat = aggregate_token_tracked_pools(asset_id=jup_id, symbol="JUP", observations=obs_incompat_quotes)
    assert agg_incompat is not None
    assert agg_incompat.price_dispersion_pct is None
    assert agg_incompat.dispersion_quote_asset_id is None

    # Liquidity comparison (500k / 100k = 5x >= 3x warning).
    liq_cmp = detect_tracked_pool_liquidity_comparison(
        asset_id=jup_id, symbol="JUP", observations=obs, thresholds=cfg
    )
    assert len(liq_cmp.events) == 1
    assert liq_cmp.events[0].event_type == "tracked_pool_liquidity_comparison"
    assert liq_cmp.events[0].metrics["largest_to_smallest_ratio"] == Decimal("5.00000000")

    # Token multi-pool activity event (asset-scoped, pool_id=None, never mislabeled as trade VWAP).
    tok_ev = detect_token_multi_pool_activity(
        asset_id=jup_id, symbol="JUP", observations=obs, thresholds=cfg
    )
    assert len(tok_ev.events) == 1
    assert tok_ev.events[0].event_type == "token_multi_pool_activity"
    assert tok_ev.events[0].asset_id == jup_id
    assert tok_ev.events[0].pool_id is None
    assert "VWAP" not in tok_ev.events[0].summary
    assert tok_ev.events[0].metrics["price_weighting_method"] == "24h_volume_weighted_snapshot_spot_price_not_trade_vwap"


# ---------------------------------------------------------------------------
# 5. Live PostgreSQL End-to-End Integration + API Metadata Test
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_v2_2_expanded_engine_multi_pool_probation_and_api_pg() -> None:
    db_settings = get_database_settings()
    engine = create_engine_from_url(db_settings.require_database_url())
    session_factory = create_session_factory(engine)

    test_pools = [POOL_A_ADDR, POOL_B_ADDR, POOL_PROB_ADDR]
    created_pool_ids: list[uuid.UUID] = []
    jup_id: uuid.UUID | None = None

    try:
        async with session_factory() as session:
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_pools)))
            await session.execute(delete(Asset).where(Asset.mint_address == JUP_MINT))
            await session.commit()

        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        async with session_factory() as session:
            dex = await upsert_dex(session, slug="raydium", name="Raydium")
            usdc = await upsert_asset(session, mint_address=USDC_MINT, symbol="USDC", name="USD Coin", is_active=True)
            jup = await upsert_asset(
                session,
                mint_address=JUP_MINT,
                symbol="JUP",
                name="Jupiter",
                is_active=True,
                discovery_source="geckoterminal_trending_pools",
                discovered_at=now - timedelta(days=5),
            )
            jup_id = jup.id

            # Pool A (monitored, Tier 1): 7 snapshots triggering snapshot volume fallback (no OHLCV candles!).
            pa = await upsert_pool(
                session,
                pool_address=POOL_A_ADDR,
                dex_id=dex.id,
                name="JUP / USDC Raydium",
                discovery_source="geckoterminal_trending_pools",
                discovered_at=now - timedelta(days=5),
                monitoring_status="monitored",
                monitoring_tier=1,
            )
            created_pool_ids.append(pa.id)
            await link_token_pool(session, asset_id=jup.id, pool_id=pa.id, token_position=0)
            await link_token_pool(session, asset_id=usdc.id, pool_id=pa.id, token_position=1)
            for i in range(6):
                await upsert_pool_snapshot(
                    session,
                    pool_id=pa.id,
                    pool_base_price_usd=Decimal("1.00"),
                    pool_liquidity_usd=Decimal("500000"),
                    pool_volume_24h_usd=Decimal("250000"),
                    pool_volume_1h_usd=Decimal("5000"),
                    source="onchain",
                    observed_at=now - timedelta(minutes=15 * (6 - i)),
                )
            await upsert_pool_snapshot(
                session,
                pool_id=pa.id,
                pool_base_price_usd=Decimal("1.00"),
                pool_liquidity_usd=Decimal("500000"),
                pool_volume_24h_usd=Decimal("300000"),
                pool_volume_1h_usd=Decimal("35000"),  # 7x baseline -> critical snapshot volume spike
                source="onchain",
                observed_at=now,
            )

            # Pool B (eligible, Tier 2): same JUP/USDC pair with $1.07 price (7% spread) & $100k liquidity (5x ratio).
            pb = await upsert_pool(
                session,
                pool_address=POOL_B_ADDR,
                dex_id=dex.id,
                name="JUP / USDC Orca",
                discovery_source="geckoterminal_trending_pools",
                discovered_at=now - timedelta(days=5),
                monitoring_status="eligible",
                monitoring_tier=2,
            )
            created_pool_ids.append(pb.id)
            await link_token_pool(session, asset_id=jup.id, pool_id=pb.id, token_position=0)
            await link_token_pool(session, asset_id=usdc.id, pool_id=pb.id, token_position=1)
            await upsert_pool_snapshot(
                session,
                pool_id=pb.id,
                pool_base_price_usd=Decimal("1.07"),
                pool_liquidity_usd=Decimal("100000"),
                pool_volume_24h_usd=Decimal("100000"),
                source="onchain",
                observed_at=now,
            )

            # Probation Pool: 3 observations, $60k liq, $45k vol -> emits emerging_pool_activity.
            pp = await upsert_pool(
                session,
                pool_address=POOL_PROB_ADDR,
                dex_id=dex.id,
                name="JUP / USDC New",
                discovery_source="geckoterminal_new_pools",
                discovered_at=now - timedelta(hours=4),
                monitoring_status="probation",
                monitoring_tier=3,
            )
            pp.probation_started_at = now - timedelta(hours=4)
            pp.probation_expires_at = now + timedelta(hours=44)
            pp.probation_observation_count = 3
            created_pool_ids.append(pp.id)
            await link_token_pool(session, asset_id=jup.id, pool_id=pp.id, token_position=0)
            await link_token_pool(session, asset_id=usdc.id, pool_id=pp.id, token_position=1)
            await upsert_pool_snapshot(
                session,
                pool_id=pp.id,
                pool_base_price_usd=Decimal("1.01"),
                pool_liquidity_usd=Decimal("60000"),
                pool_volume_24h_usd=Decimal("45000"),
                source="onchain",
                observed_at=now,
            )
            await session.commit()

        # Run 1: detects snapshot volume fallback, emerging pool, cross-pool price & liquidity, and token aggregate.
        run1 = await run_intelligence_detection(session_factory)
        assert run1.errors == ()

        async with session_factory() as session:
            events = list(
                (
                    await session.execute(
                        select(IntelligenceEvent).where(
                            (IntelligenceEvent.pool_id.in_(created_pool_ids))
                            | (IntelligenceEvent.asset_id == jup_id)
                        )
                    )
                )
                .scalars()
                .all()
            )
            types_found = {e.event_type for e in events}
            assert "pool_snapshot_volume_spike" in types_found
            assert "emerging_pool_activity" in types_found
            assert "tracked_pool_price_divergence" in types_found
            assert "tracked_pool_liquidity_comparison" in types_found
            assert "token_multi_pool_activity" in types_found

            for ev in events:
                assert ev.rule_version == "v2.2"
                assert ev.significance_score is not None
                assert ev.significance_tier in ("detected_condition", "meaningful_event", "report_worthy")
                assert ev.event_group_key is not None

            sample_group = events[0].event_group_key
            sample_tier = events[0].significance_tier

        # Run 2: idempotent rerun creates 0 duplicates.
        run2 = await run_intelligence_detection(session_factory)
        assert run2.errors == ()
        assert run2.events_created == 0
        assert run2.events_deduplicated >= 5

        # Verify read-only API exposes V2.2 metadata and supports significance_tier & event_group_key filters.
        app = create_app(engine=engine, settings=db_settings)
        app.state.engine = engine
        app.state.session_factory = session_factory
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get(
                "/api/v1/intelligence/events",
                params={"significance_tier": sample_tier, "event_group_key": sample_group},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["pagination"]["total"] >= 1
        item = body["items"][0]
        assert item["significance_tier"] == sample_tier
        assert item["event_group_key"] == sample_group
        assert item["rule_version"] == "v2.2"
        assert "score_breakdown" in item["confidence_meta"]

    finally:
        async with session_factory() as session:
            if created_pool_ids:
                await session.execute(
                    delete(IntelligenceEvent).where(IntelligenceEvent.pool_id.in_(created_pool_ids))
                )
            if jup_id is not None:
                await session.execute(
                    delete(IntelligenceEvent).where(IntelligenceEvent.asset_id == jup_id)
                )
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_pools)))
            await session.execute(delete(Asset).where(Asset.mint_address == JUP_MINT))
            await session.commit()
        await engine.dispose()
