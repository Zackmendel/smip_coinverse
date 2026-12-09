from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid
import pytest
from sqlalchemy import select, text

from backend.config import get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url, create_session_factory
from backend.intelligence import IntelligenceThresholds, run_intelligence_detection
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
from backend.intelligence.types import DetectedEvent
from backend.models.intelligence import IntelligenceEvent
from backend.repositories.intelligence import insert_intelligence_event_idempotent
from backend.scripts.detect_intelligence import format_detection_summary

T0 = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
THRESHOLDS = IntelligenceThresholds()


# ---------------------------------------------------------------------------
# A. Aggregated token price movement & rolling volatility
# ---------------------------------------------------------------------------


def test_aggregated_price_movement_insufficient_history_skips() -> None:
    asset_id = uuid.uuid4()
    outcome = detect_aggregated_price_movement(
        asset_id=asset_id,
        symbol="SOL",
        snapshots=[MarketSnapshotPoint(1, 10, Decimal("60.0"), T0, "coingecko")],
        thresholds=THRESHOLDS,
    )
    assert outcome.status == "skipped"
    assert "insufficient_history" in (outcome.skip_reason or "")
    assert outcome.events == ()


def test_aggregated_price_movement_1h_24h_7d_and_volatility_boundaries() -> None:
    asset_id = uuid.uuid4()
    snaps = [
        MarketSnapshotPoint(1, 101, Decimal("40.00"), T0 - timedelta(days=7), "coingecko"),
        MarketSnapshotPoint(2, 102, Decimal("50.00"), T0 - timedelta(hours=24), "coingecko"),
        MarketSnapshotPoint(3, 103, Decimal("48.00"), T0 - timedelta(hours=5), "coingecko"),
        MarketSnapshotPoint(4, 104, Decimal("56.00"), T0 - timedelta(hours=4), "coingecko"),
        MarketSnapshotPoint(5, 105, Decimal("47.00"), T0 - timedelta(hours=3), "coingecko"),
        MarketSnapshotPoint(6, 106, Decimal("58.00"), T0 - timedelta(hours=2), "coingecko"),
        MarketSnapshotPoint(7, 107, Decimal("54.00"), T0 - timedelta(hours=1), "coingecko"),
        MarketSnapshotPoint(8, 108, Decimal("60.00"), T0, "coingecko"),  # +11.11% 1h (crit), +20% 24h (crit), +50% 7d (crit)
    ]
    outcome = detect_aggregated_price_movement(
        asset_id=asset_id,
        symbol="SOL",
        snapshots=snaps,
        thresholds=THRESHOLDS,
    )
    assert outcome.status == "ok"
    by_type = {e.event_type: e for e in outcome.events}
    assert set(by_type.keys()) == {
        "aggregated_price_move_1h",
        "aggregated_price_move_24h",
        "aggregated_price_move_7d",
        "aggregated_volatility_spike",
    }
    assert by_type["aggregated_price_move_1h"].severity == "critical"
    assert by_type["aggregated_price_move_24h"].metrics["return_pct"] == Decimal("20.000000")
    assert by_type["aggregated_price_move_7d"].metrics["prior_snapshot_id"] == 1
    assert by_type["aggregated_price_move_7d"].metrics["current_raw_api_response_id"] == 108
    assert by_type["aggregated_volatility_spike"].severity == "critical"


# ---------------------------------------------------------------------------
# B. Pool-vs-market price dislocation (base/quote mapping & staleness)
# ---------------------------------------------------------------------------


def test_price_dislocation_maps_base_and_quote_and_rejects_stale_pairs() -> None:
    asset_id = uuid.uuid4()
    pool_id = uuid.uuid4()

    # Base position (0) -> uses pool_base_price_usd (62.0 vs 60.0 = +3.333333% -> warning)
    base_res = detect_price_dislocation(
        asset_id=asset_id,
        symbol="SOL",
        pool_id=pool_id,
        pool_name="SOL / USDC",
        token_position=0,
        pool_snapshot_id=11,
        pool_raw_api_response_id=201,
        pool_base_price_usd=Decimal("62.00"),
        pool_quote_price_usd=Decimal("1.00"),
        pool_liquidity_usd=Decimal("5000000"),
        pool_observed_at=T0,
        pool_source="onchain",
        market_snapshot_id=22,
        market_raw_api_response_id=202,
        market_price_usd=Decimal("60.00"),
        market_observed_at=T0 - timedelta(seconds=30),
        market_source="coingecko",
        thresholds=THRESHOLDS,
    )
    assert base_res.status == "ok"
    assert len(base_res.events) == 1
    assert base_res.events[0].severity == "warning"
    assert base_res.events[0].metrics["token_position"] == "base"
    assert base_res.events[0].metrics["pct_diff"] == Decimal("3.333333")

    # Quote position (1) -> uses pool_quote_price_usd (0.94 vs 1.00 = -6.0% -> critical)
    quote_res = detect_price_dislocation(
        asset_id=asset_id,
        symbol="USDC",
        pool_id=pool_id,
        pool_name="SOL / USDC",
        token_position=1,
        pool_snapshot_id=11,
        pool_raw_api_response_id=201,
        pool_base_price_usd=Decimal("60.00"),
        pool_quote_price_usd=Decimal("0.94"),
        pool_liquidity_usd=Decimal("5000000"),
        pool_observed_at=T0,
        pool_source="onchain",
        market_snapshot_id=23,
        market_raw_api_response_id=203,
        market_price_usd=Decimal("1.00"),
        market_observed_at=T0,
        market_source="coingecko",
        thresholds=THRESHOLDS,
    )
    assert quote_res.status == "ok"
    assert quote_res.events[0].severity == "critical"
    assert quote_res.events[0].metrics["token_position"] == "quote"

    # Stale timestamp skew (> 600s) -> skipped
    stale = detect_price_dislocation(
        asset_id=asset_id,
        symbol="SOL",
        pool_id=pool_id,
        pool_name="SOL / USDC",
        token_position=0,
        pool_snapshot_id=11,
        pool_raw_api_response_id=201,
        pool_base_price_usd=Decimal("70.00"),
        pool_quote_price_usd=Decimal("1.00"),
        pool_liquidity_usd=Decimal("5000000"),
        pool_observed_at=T0,
        pool_source="onchain",
        market_snapshot_id=22,
        market_raw_api_response_id=202,
        market_price_usd=Decimal("60.00"),
        market_observed_at=T0 - timedelta(minutes=20),
        market_source="coingecko",
        thresholds=THRESHOLDS,
    )
    assert stale.status == "skipped"
    assert "stale_or_mismatched_timestamps" in (stale.skip_reason or "")


# ---------------------------------------------------------------------------
# C. Pool volume spike detection
# ---------------------------------------------------------------------------


def test_pool_volume_spike_baseline_and_insufficient_history() -> None:
    pool_id = uuid.uuid4()
    # Insufficient history (< 25 candles)
    short = [CandlePoint(i, 300, T0 - timedelta(hours=10 - i), Decimal("5000"), "onchain") for i in range(10)]
    assert detect_pool_volume_spike(pool_id=pool_id, pool_name="SOL / USDC", candles=short, thresholds=THRESHOLDS).status == "skipped"

    # 24 baseline candles at $10,000 + latest candle at $40,000 -> 4.0x warning
    candles = [
        CandlePoint(i, 300, T0 - timedelta(hours=24 - i), Decimal("10000"), "onchain")
        for i in range(24)
    ]
    candles.append(CandlePoint(99, 301, T0, Decimal("40000"), "onchain"))

    res = detect_pool_volume_spike(pool_id=pool_id, pool_name="SOL / USDC", candles=candles, thresholds=THRESHOLDS)
    assert res.status == "ok"
    assert len(res.events) == 1
    assert res.events[0].severity == "warning"
    assert res.events[0].metrics["spike_ratio"] == Decimal("4.00000000")
    assert res.events[0].metrics["baseline_median_volume_usd"] == Decimal("10000")


# ---------------------------------------------------------------------------
# D. Pool liquidity shift detection
# ---------------------------------------------------------------------------


def test_liquidity_shift_requires_both_pct_and_abs_thresholds() -> None:
    pool_id = uuid.uuid4()
    # Large % (-25%) on tiny pool ($10k -> $7.5k, abs -$2.5k < $50k min) -> no event
    small_pool = [
        PoolLiquidityPoint(1, 10, Decimal("10000"), T0 - timedelta(hours=1), "onchain"),
        PoolLiquidityPoint(2, 11, Decimal("7500"), T0, "onchain"),
    ]
    res_small = detect_liquidity_shift(pool_id=pool_id, pool_name="TINY", snapshots=small_pool, thresholds=THRESHOLDS)
    assert res_small.status == "ok"
    assert res_small.events == ()

    # Large % (-35%) AND large abs (-$3.5M) -> critical
    big_drop = [
        PoolLiquidityPoint(3, 12, Decimal("10000000"), T0 - timedelta(hours=1), "onchain"),
        PoolLiquidityPoint(4, 13, Decimal("6500000"), T0, "onchain"),
    ]
    res_big = detect_liquidity_shift(pool_id=pool_id, pool_name="SOL / USDC", snapshots=big_drop, thresholds=THRESHOLDS)
    assert res_big.status == "ok"
    assert len(res_big.events) == 1
    assert res_big.events[0].severity == "critical"
    assert res_big.events[0].metrics["pct_change"] == Decimal("-35.000000")
    assert res_big.events[0].metrics["abs_change_usd"] == Decimal("-3500000")


# ---------------------------------------------------------------------------
# E. Orderflow imbalance & G. Anomalous trade detection
# ---------------------------------------------------------------------------


def test_orderflow_imbalance_and_anomalous_trade_detection() -> None:
    pool_id = uuid.uuid4()
    # 20 buys of $2,000 ($40k) + 2 sells of $1,000 ($2k) + 1 massive buy of $120,000
    trades = [
        TradePoint(i, f"buy_{i}", 400, "buy", Decimal("2000"), False, T0 - timedelta(seconds=60 - i), "onchain")
        for i in range(20)
    ]
    trades.append(TradePoint(21, "sell_1", 400, "sell", Decimal("1000"), False, T0 - timedelta(seconds=10), "onchain"))
    trades.append(TradePoint(22, "sell_2", 400, "sell", Decimal("1000"), False, T0 - timedelta(seconds=5), "onchain"))
    trades.append(TradePoint(23, "whale_buy", 401, "buy", Decimal("120000"), False, T0, "onchain"))

    of = detect_orderflow_imbalance(pool_id=pool_id, pool_name="SOL / USDC", trades=trades, thresholds=THRESHOLDS)
    assert of.status == "ok"
    assert len(of.events) == 1
    assert of.events[0].severity == "critical"
    assert of.events[0].metrics["imbalance"] > Decimal("0.9")

    anom = detect_anomalous_trades(pool_id=pool_id, pool_name="SOL / USDC", trades=trades, thresholds=THRESHOLDS)
    assert anom.status == "ok"
    assert len(anom.events) == 1
    assert anom.events[0].severity == "critical"
    assert anom.events[0].dedupe_key == f"anomalous_trade:{pool_id}:whale_buy"
    assert "exceeds_critical_usd_threshold" in anom.events[0].metrics["reasons"]


# ---------------------------------------------------------------------------
# H. Holder concentration guard (unclassified vs token_account vs wallet_owner)
# ---------------------------------------------------------------------------


def test_holder_concentration_never_mislabels_unclassified_or_token_accounts_as_owners() -> None:
    asset_id = uuid.uuid4()

    # Provider-unclassified holders summing to 60% -> emits unclassified_holder_concentration, NEVER wallet_owner_concentration
    unclassified = [
        HolderPoint(1, 500, "provider_unclassified", "Addr1", None, 1, "LP", Decimal("35.0"), T0, "onchain"),
        HolderPoint(2, 500, "provider_unclassified", "Addr2", None, 2, None, Decimal("25.0"), T0, "onchain"),
    ]
    res_uncl = detect_holder_concentration(asset_id=asset_id, symbol="SOL", holders=unclassified, thresholds=THRESHOLDS)
    assert res_uncl.status == "ok"
    assert len(res_uncl.events) == 1
    assert res_uncl.events[0].event_type == "unclassified_holder_concentration"
    assert res_uncl.events[0].metrics["verified_wallet_owner_data"] is False

    # Token-account-only records without pct_supply -> explicitly skipped as deferred
    tok_accounts = [
        HolderPoint(3, 501, "token_account", "Acct1", None, 1, None, None, T0, "solana_rpc"),
    ]
    res_tok = detect_holder_concentration(asset_id=asset_id, symbol="USDC", holders=tok_accounts, thresholds=THRESHOLDS)
    assert res_tok.status == "skipped"
    assert "deferred_wallet_owner_concentration" in (res_tok.skip_reason or "")


# ---------------------------------------------------------------------------
# PostgreSQL integration tests: ON CONFLICT DO NOTHING evidence preservation
# ---------------------------------------------------------------------------


async def _require_live_engine():
    settings = get_database_settings()
    if settings.database_url is None:
        pytest.skip("DATABASE_URL not configured")
    engine = create_engine_from_url(settings.database_url.get_secret_value())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip("Local PostgreSQL is not reachable")
    return engine


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_intelligence_event_deduplication_preserves_original_evidence() -> None:
    """Re-inserting an event with the same dedupe_key must NOT overwrite original historical evidence."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    key = f"test_dedupe:{uuid.uuid4()}"

    ev_original = DetectedEvent(
        event_type="pool_volume_spike",
        severity="warning",
        title="Original Spike",
        summary="Original evidence",
        metrics={"spike_ratio": Decimal("3.5"), "candle_id": 10},
        dedupe_key=key,
        detected_at=T0,
    )
    ev_recalculated = DetectedEvent(
        event_type="pool_volume_spike",
        severity="critical",
        title="Modified Spike",
        summary="Should NOT overwrite",
        metrics={"spike_ratio": Decimal("9.9"), "candle_id": 10},
        dedupe_key=key,
        detected_at=T0 + timedelta(minutes=5),
    )

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            async with session_factory(bind=conn) as session:
                id1, created1 = await insert_intelligence_event_idempotent(session, ev_original)
                id2, created2 = await insert_intelligence_event_idempotent(session, ev_recalculated)

                assert created1 is True and id1 is not None
                assert created2 is False and id2 is None

                stored = (
                    await session.execute(select(IntelligenceEvent).where(IntelligenceEvent.dedupe_key == key))
                ).scalar_one()
                assert stored.title == "Original Spike"
                assert stored.severity == "warning"
                assert stored.metrics_json["spike_ratio"] == "3.5"
            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_engine_repeated_execution_is_idempotent() -> None:
    """Running the full intelligence engine twice creates zero duplicate events on the second pass."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    try:
        summary1 = await run_intelligence_detection(session_factory)
        summary2 = await run_intelligence_detection(session_factory)

        assert summary1.errors == ()
        assert summary2.errors == ()
        assert summary2.events_created == 0
        assert summary2.events_deduplicated >= summary1.events_created

        lines = format_detection_summary(summary2)
        assert any("observations_analyzed:" in line for line in lines)
    finally:
        await engine.dispose()
