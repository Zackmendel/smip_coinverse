"""Focused V2.5-C2 tests for sentiment, on-chain activity engines, RPC telemetry, and 60m pipeline integration.

Zero live external provider calls. Deterministic fixtures and exact Decimal assertions throughout.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

import pytest
from sqlalchemy import text

from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.intelligence.onchain_activity import (
    AssetSupplyInput,
    DexAggregateInputs,
    DexPoolSnapshotInput,
    HolderRowInput,
    ObservedTradeInput,
    compute_and_persist_dex_aggregate,
    compute_and_persist_network_telemetry,
    compute_dex_aggregate_activity,
    compute_network_telemetry,
)
from backend.intelligence.sentiment import (
    SOL_MINT_ADDRESS,
    AssetMarketObservation,
    IntelligenceEventInput,
    NewsContextInput,
    PoolLiquidityAnchor,
    PoolSentimentObservation,
    SentimentInputs,
    compute_and_persist_market_sentiment,
    compute_market_sentiment,
)
from backend.pipeline.metrics import (
    METRICS_SNAPSHOT_INTERVAL,
    is_snapshot_due,
    run_v2_5_metrics_stage,
)
from backend.providers.solana_rpc import SolanaRPCResponse

T0 = datetime(2099, 5, 1, 12, 15, 0, tzinfo=timezone.utc)


def _get_live_app_url() -> str | None:
    settings = get_database_settings()
    if settings.database_url is None:
        return None
    return settings.database_url.get_secret_value()


async def _require_live_engine():
    url = _get_live_app_url()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    engine = create_engine_from_url(url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"PostgreSQL not reachable: {exc}")
    return engine


def _make_full_sentiment_inputs(
    *,
    num_assets: int = 10,
    num_pools: int = 10,
    monitored_total: int = 10,
    sol_change: Decimal = Decimal("7.5"),
    events: tuple[IntelligenceEventInput, ...] = (),
    detection_run_fresh: bool = True,
) -> SentimentInputs:
    assets: list[AssetMarketObservation] = [
        AssetMarketObservation(
            asset_id=uuid.uuid4(),
            symbol="SOL",
            mint_address=SOL_MINT_ADDRESS,
            coingecko_id="solana",
            price_change_24h_pct=sol_change,
            aggregated_volume_24h_usd=Decimal("500000"),
            observed_at=T0 - timedelta(minutes=5),
        )
    ]
    for i in range(1, num_assets):
        assets.append(
            AssetMarketObservation(
                asset_id=uuid.uuid4(),
                symbol=f"TOK{i}",
                mint_address=f"Mint{i:040d}",
                coingecko_id=f"tok-{i}",
                price_change_24h_pct=Decimal("4.0") if i % 2 == 1 else Decimal("-2.0"),
                aggregated_volume_24h_usd=Decimal("100000"),
                observed_at=T0 - timedelta(minutes=5),
            )
        )

    pools: list[PoolSentimentObservation] = []
    anchors: list[PoolLiquidityAnchor] = []
    for i in range(num_pools):
        pid = uuid.uuid4()
        pools.append(
            PoolSentimentObservation(
                pool_id=pid,
                buys_24h=60,
                sells_24h=40,
                pool_liquidity_usd=Decimal("110000"),
                observed_at=T0 - timedelta(minutes=5),
            )
        )
        anchors.append(
            PoolLiquidityAnchor(
                pool_id=pid,
                pool_liquidity_usd=Decimal("100000"),
                observed_at=T0 - timedelta(hours=24),
            )
        )

    return SentimentInputs(
        as_of=T0,
        tracked_assets_total=num_assets,
        asset_observations=tuple(assets),
        monitored_eligible_pools_total=monitored_total,
        fresh_pool_observations=tuple(pools),
        liquidity_anchors_24h=tuple(anchors),
        deep_detail_pools_observed_count=4,
        detection_run_fresh=detection_run_fresh,
        latest_detection_completed_at=T0 - timedelta(minutes=10) if detection_run_fresh else None,
        intelligence_events=events,
        news_context=NewsContextInput(
            news_count_24h=3,
            publishers=("CoinDesk",),
            sample_headlines=("Solana DEX volumes steady",),
            latest_ingested_at=T0 - timedelta(minutes=30),
        ),
    )


# ---------------------------------------------------------------------------
# 1. Sentiment engine tests (smip-sentiment-v1.0)
# ---------------------------------------------------------------------------


def test_sentiment_all_five_pillars_high_confidence_and_exact_decimal_math() -> None:
    inputs = _make_full_sentiment_inputs(num_assets=10, num_pools=10, monitored_total=10)
    res = compute_market_sentiment(inputs)

    # Pillar 1a (0.15): SOL +7.5% -> 50 + (7.5/15)*50 = 75.00
    # Pillar 1b (0.20): V_up = 500k + 5*100k = 1,000k; V_down = 4*100k = 400k; V_total = 1,400k
    #                   -> 50 + 50 * (600/1400) = 71.43
    # Pillar 2  (0.25): buy_transaction_share = 600 / 1000 = 0.60 -> (0.60-0.35)/0.30*100 = 83.33
    # Pillar 3  (0.25): matched liq 1,100k vs 1,000k (+10%) -> 50 + (10/20)*50 = 75.00
    # Pillar 4  (0.15): fresh detection, 0 qualifying events -> 50.00 (available_zero_events)
    # Composite = 0.15*75 + 0.20*71.43 + 0.25*83.33 + 0.25*75 + 0.15*50
    #           = 11.25 + 14.286 + 20.8325 + 18.75 + 7.50 = 72.6185 -> 72.62
    assert res.status == "computed"
    assert res.pillar_completeness == Decimal("1.00")
    assert res.composite_score == Decimal("72.62")
    assert res.classification == "moderately_bullish"
    assert res.confidence == "high"
    assert res.coverage_metadata["is_exhaustive"] is False
    pillars = res.contributing_indicators["pillars"]
    assert pillars["dex_buy_transaction_share"]["metric_semantics"] == "transaction_count_share_not_usd_orderflow"
    assert pillars["orthogonal_intelligence"]["status"] == "available_zero_events"
    assert pillars["external_news_context"]["base_weight"] == "0.00"


def test_sentiment_separates_pillar_completeness_from_coverage_and_confidence() -> None:
    # 100% pillar completeness (all 5 pillars available), but only 4 of 20 monitored pools fresh (< 50% coverage)
    inputs = _make_full_sentiment_inputs(num_assets=10, num_pools=4, monitored_total=20)
    res = compute_market_sentiment(inputs)

    assert res.status == "computed"
    assert res.pillar_completeness == Decimal("1.00")
    assert res.confidence == "low"
    assert res.coverage_metadata["dex_pool_coverage_ratio"] == "0.2000"
    assert res.coverage_metadata["is_exhaustive"] is False


def test_sentiment_reweighting_and_insufficient_data_below_0_50() -> None:
    # Only SOL (0.15) and stale detection -> missing breadth (<3 assets), missing DEX (<3 pools), missing liquidity
    sol_only = AssetMarketObservation(
        asset_id=uuid.uuid4(),
        symbol="SOL",
        mint_address=SOL_MINT_ADDRESS,
        coingecko_id="solana",
        price_change_24h_pct=Decimal("10.0"),
        aggregated_volume_24h_usd=Decimal("500000"),
        observed_at=T0 - timedelta(minutes=5),
    )
    inputs = SentimentInputs(
        as_of=T0,
        tracked_assets_total=5,
        asset_observations=(sol_only,),
        monitored_eligible_pools_total=10,
        fresh_pool_observations=(),
        liquidity_anchors_24h=(),
        deep_detail_pools_observed_count=0,
        detection_run_fresh=False,
        latest_detection_completed_at=None,
        intelligence_events=(),
        news_context=NewsContextInput(0, (), (), None),
    )
    res = compute_market_sentiment(inputs)
    assert res.pillar_completeness == Decimal("0.15")
    assert res.status == "insufficient_data"
    assert res.composite_score is None
    assert res.classification is None
    assert res.confidence == "low"
    assert "pillar_completeness_below_0_50" in res.limitations

    # Now provide SOL (0.15) + DEX (0.25) + Pillar 4 fresh zero-events (0.15) => completeness = 0.55 (>= 0.50)
    pools = tuple(
        PoolSentimentObservation(
            pool_id=uuid.uuid4(),
            buys_24h=50,
            sells_24h=50,
            pool_liquidity_usd=Decimal("50000"),
            observed_at=T0 - timedelta(minutes=5),
        )
        for _ in range(5)
    )
    partial_inputs = SentimentInputs(
        as_of=T0,
        tracked_assets_total=5,
        asset_observations=(sol_only,),
        monitored_eligible_pools_total=5,
        fresh_pool_observations=pools,
        liquidity_anchors_24h=(),  # Pillar 3 missing
        deep_detail_pools_observed_count=0,
        detection_run_fresh=True,
        latest_detection_completed_at=T0 - timedelta(minutes=5),
        intelligence_events=(),
        news_context=NewsContextInput(0, (), (), None),
    )
    partial_res = compute_market_sentiment(partial_inputs)
    # SOL +10% -> 83.33 (w=0.15/0.55); DEX 0.50 -> 50.00 (w=0.25/0.55); P4 -> 50.00 (w=0.15/0.55)
    # Composite = (83.33*15 + 50*25 + 50*15) / 55 = (1249.95 + 1250 + 750) / 55 = 59.09
    assert partial_res.status == "computed"
    assert partial_res.pillar_completeness == Decimal("0.55")
    assert partial_res.composite_score == Decimal("59.09")
    assert partial_res.confidence == "low"


def test_sentiment_pillar_4_direction_rules_dedup_and_stale_detection() -> None:
    events = (
        # Constructive emerging_pool_activity: buys=60, sells=40 (total=100 >= 50, share=0.60 >= 0.55) -> +1
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="emerging_pool_activity",
            significance_score=Decimal("80.00"),
            significance_tier="report_worthy",
            event_group_key="grp:discovery:pool:p1:2099-05-01T12:00Z",
            dedupe_key="emg:1",
            metrics_json={"buys_24h": 60, "sells_24h": 40},
            detected_at=T0 - timedelta(hours=1),
        ),
        # Duplicate in same group -> must NOT double-count
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="emerging_pool_activity",
            significance_score=Decimal("65.00"),
            significance_tier="meaningful_event",
            event_group_key="grp:discovery:pool:p1:2099-05-01T12:00Z",
            dedupe_key="emg:1b",
            metrics_json={"buys_24h": 70, "sells_24h": 30},
            detected_at=T0 - timedelta(minutes=30),
        ),
        # Neutral emerging_pool_activity: buy_share = 50/100 = 0.50 (< 0.55) -> 0 (excluded)
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="emerging_pool_activity",
            significance_score=Decimal("75.00"),
            significance_tier="report_worthy",
            event_group_key="grp:discovery:pool:p2:2099-05-01T12:00Z",
            dedupe_key="emg:2",
            metrics_json={"buys_24h": 50, "sells_24h": 50},
            detected_at=T0 - timedelta(hours=1),
        ),
        # Evidence-directed anomalous_trade sell -> -1 (weight 60)
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="anomalous_trade",
            significance_score=Decimal("60.00"),
            significance_tier="meaningful_event",
            event_group_key="grp:trading_activity:pool:p3:2099-05-01T12:00Z",
            dedupe_key="anom:1",
            metrics_json={"kind": "sell", "pool_volume_usd": "150000"},
            detected_at=T0 - timedelta(hours=2),
        ),
        # Excluded overlapping & structural events -> MUST NOT affect score
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="pool_volume_spike",
            significance_score=Decimal("95.00"),
            significance_tier="report_worthy",
            event_group_key="grp:volume:pool:p4:2099-05-01T12:00Z",
            dedupe_key="vol:1",
            metrics_json={},
            detected_at=T0 - timedelta(hours=1),
        ),
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="price_dislocation",
            significance_score=Decimal("90.00"),
            significance_tier="report_worthy",
            event_group_key="grp:dislocation:pool:p5:2099-05-01T12:00Z",
            dedupe_key="disloc:1",
            metrics_json={"pct_diff": "-5.5"},
            detected_at=T0 - timedelta(hours=1),
        ),
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="unclassified_holder_concentration",
            significance_score=Decimal("85.00"),
            significance_tier="report_worthy",
            event_group_key="grp:holder_activity:asset:a1:2099-05-01T12:00Z",
            dedupe_key="hold:1",
            metrics_json={},
            detected_at=T0 - timedelta(hours=1),
        ),
    )

    res = compute_market_sentiment(_make_full_sentiment_inputs(events=events, detection_run_fresh=True))
    p4 = res.contributing_indicators["pillars"]["orthogonal_intelligence"]
    # S_pos = 80 (1 group), S_neg = 60 (1 group), S_total = 140
    # Score = 50 + ((80 - 60) / 140) * 50 = 50 + 7.1428... = 57.14
    assert p4["status"] == "available"
    assert p4["positive_event_groups"] == 1
    assert p4["negative_event_groups"] == 1
    assert p4["score"] == "57.14"
    assert p4["contextual_excluded_event_counts"]["price_dislocation"] == 1
    assert p4["contextual_excluded_event_counts"]["unclassified_holder_concentration"] == 1
    assert p4["contextual_excluded_event_counts"]["pool_volume_spike"] == 1

    # Stale detection run excludes Pillar 4 completely rather than scoring 50.00
    stale_res = compute_market_sentiment(
        _make_full_sentiment_inputs(events=events, detection_run_fresh=False)
    )
    assert stale_res.pillar_completeness == Decimal("0.85")
    assert stale_res.contributing_indicators["pillars"]["orthogonal_intelligence"]["status"] == "stale_or_unavailable"
    assert "pillar_4_detection_stale_or_unavailable" in stale_res.limitations


def test_sentiment_pillar_4_group_net_max_weight_damping_and_filtering() -> None:
    # 1. Mixed-direction group: buy (80) + sell (60) -> group_net = +20 > 0 -> +1 vote with weight max(80, 60) = 80
    # 2. Balanced group: buy (70) + sell (70) -> group_net = 0 -> neutral (0 directional vote)
    # 3. Low-tier ('detected_condition'), null significance_score, and out-of-window (> 24h old or future) -> excluded
    events = (
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="anomalous_trade",
            significance_score=Decimal("80.00"),
            significance_tier="report_worthy",
            event_group_key="grp:mixed",
            dedupe_key="m1",
            metrics_json={"kind": "buy", "pool_volume_usd": "200000"},
            detected_at=T0 - timedelta(hours=1),
        ),
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="anomalous_trade",
            significance_score=Decimal("60.00"),
            significance_tier="meaningful_event",
            event_group_key="grp:mixed",
            dedupe_key="m2",
            metrics_json={"kind": "sell", "pool_volume_usd": "120000"},
            detected_at=T0 - timedelta(minutes=30),
        ),
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="anomalous_trade",
            significance_score=Decimal("70.00"),
            significance_tier="meaningful_event",
            event_group_key="grp:balanced",
            dedupe_key="b1",
            metrics_json={"kind": "buy", "pool_volume_usd": "150000"},
            detected_at=T0 - timedelta(hours=2),
        ),
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="anomalous_trade",
            significance_score=Decimal("70.00"),
            significance_tier="meaningful_event",
            event_group_key="grp:balanced",
            dedupe_key="b2",
            metrics_json={"kind": "sell", "pool_volume_usd": "150000"},
            detected_at=T0 - timedelta(hours=2),
        ),
        # Excluded: low tier
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="anomalous_trade",
            significance_score=Decimal("45.00"),
            significance_tier="detected_condition",
            event_group_key="grp:low_tier",
            dedupe_key="lt1",
            metrics_json={"kind": "sell", "pool_volume_usd": "90000"},
            detected_at=T0 - timedelta(hours=1),
        ),
        # Excluded: null significance_score
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="anomalous_trade",
            significance_score=None,
            significance_tier="report_worthy",
            event_group_key="grp:null_score",
            dedupe_key="ns1",
            metrics_json={"kind": "sell", "pool_volume_usd": "90000"},
            detected_at=T0 - timedelta(hours=1),
        ),
        # Excluded: older than 24h
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="anomalous_trade",
            significance_score=Decimal("95.00"),
            significance_tier="report_worthy",
            event_group_key="grp:too_old",
            dedupe_key="old1",
            metrics_json={"kind": "sell", "pool_volume_usd": "90000"},
            detected_at=T0 - timedelta(hours=24, seconds=1),
        ),
        # Excluded: future timestamp > T0
        IntelligenceEventInput(
            event_id=uuid.uuid4(),
            event_type="anomalous_trade",
            significance_score=Decimal("95.00"),
            significance_tier="report_worthy",
            event_group_key="grp:future",
            dedupe_key="fut1",
            metrics_json={"kind": "sell", "pool_volume_usd": "90000"},
            detected_at=T0 + timedelta(seconds=1),
        ),
    )

    res = compute_market_sentiment(_make_full_sentiment_inputs(events=events, detection_run_fresh=True))
    p4 = res.contributing_indicators["pillars"]["orthogonal_intelligence"]
    # S_pos = 80 (1 group: grp:mixed), S_neg = 0, neutral_balanced_groups = 1 (grp:balanced)
    # Damped by max(S_total, 100) = 100 -> 50 + (80 / 100) * 50 = 90.00
    assert p4["status"] == "available"
    assert p4["positive_event_groups"] == 1
    assert p4["negative_event_groups"] == 0
    assert p4["neutral_balanced_groups"] == 1
    assert p4["positive_weight_sum"] == "80.00"
    assert p4["negative_weight_sum"] == "0.00"
    assert p4["score"] == "90.00"


def test_sentiment_exact_confidence_boundaries_low_medium_high() -> None:
    # 1. Exact HIGH boundary: completeness=1.00, breadth=10, fresh_pools=10, dex_cov=0.80 (10/12? no 10/12=0.8333, 8/10? need >=10 fresh -> 10/12=0.8333, 12/15=0.8000), matched=5 (5/10=0.50)
    high_inputs = _make_full_sentiment_inputs(num_assets=10, num_pools=12, monitored_total=15)
    # Restrict anchors to exactly 6 of 12 pools (matched_cohort_ratio = 6/12 = 0.5000, >= 5)
    high_inputs = SentimentInputs(
        **{
            **{f: getattr(high_inputs, f) for f in high_inputs.__dataclass_fields__},
            "liquidity_anchors_24h": high_inputs.liquidity_anchors_24h[:6],
        }
    )
    high_res = compute_market_sentiment(high_inputs)
    assert high_res.pillar_completeness == Decimal("1.00")
    assert high_res.coverage_metadata["dex_pool_coverage_ratio"] == "0.8000"
    assert high_res.coverage_metadata["matched_cohort_ratio"] == "0.5000"
    assert high_res.confidence == "high"
    # Verify all required §11.1 coverage_metadata keys
    for key in (
        "tracked_assets_total",
        "eligible_breadth_assets_count",
        "breadth_coverage_ratio",
        "monitored_eligible_pools_total",
        "fresh_pools_observed_count",
        "dex_pool_coverage_ratio",
        "matched_liquidity_cohort_pools_count",
        "matched_cohort_ratio",
        "deep_detail_pools_observed_count",
        "is_exhaustive",
        "coverage_disclosure",
    ):
        assert key in high_res.coverage_metadata
    assert high_res.coverage_metadata["is_exhaustive"] is False

    # 2. MEDIUM: drop matched_cohort_ratio below 0.50 (5/12 = 0.4167) -> still completeness=1.00, drops high -> medium
    med_cohort = SentimentInputs(
        **{
            **{f: getattr(high_inputs, f) for f in high_inputs.__dataclass_fields__},
            "liquidity_anchors_24h": high_inputs.liquidity_anchors_24h[:5],
        }
    )
    assert compute_market_sentiment(med_cohort).confidence == "medium"

    # 3. MEDIUM: completeness = 0.85 (stale detection) with otherwise high coverage -> medium
    med_completeness = compute_market_sentiment(
        _make_full_sentiment_inputs(num_assets=10, num_pools=10, monitored_total=10, detection_run_fresh=False)
    )
    assert med_completeness.pillar_completeness == Decimal("0.85")
    assert med_completeness.confidence == "medium"

    # 4. MEDIUM: breadth = 9 (< 10) with completeness=1.00 and 100% pool coverage -> medium
    med_breadth = compute_market_sentiment(
        _make_full_sentiment_inputs(num_assets=9, num_pools=10, monitored_total=10)
    )
    assert med_breadth.confidence == "medium"

    # 5. LOW: breadth = 4 (< 5) even with completeness=1.00 and 100% pool coverage -> low
    low_breadth = compute_market_sentiment(
        _make_full_sentiment_inputs(num_assets=4, num_pools=10, monitored_total=10)
    )
    assert low_breadth.pillar_completeness == Decimal("1.00")
    assert low_breadth.confidence == "low"

    # 6. LOW: dex_pool_coverage_ratio < 0.50 (5/11 = 0.4545) even with completeness=1.00 -> low
    low_cov = compute_market_sentiment(
        _make_full_sentiment_inputs(num_assets=10, num_pools=5, monitored_total=11)
    )
    assert low_cov.pillar_completeness == Decimal("1.00")
    assert low_cov.confidence == "low"


# ---------------------------------------------------------------------------
# 2. On-chain activity & Solana RPC network telemetry tests
# ---------------------------------------------------------------------------


def test_dex_aggregate_deduplication_trades_exact_anomaly_join_and_holder_subject_types() -> None:
    pool_a = uuid.uuid4()
    pool_b = uuid.uuid4()
    asset_sol = uuid.uuid4()
    asset_bonk = uuid.uuid4()

    # Include TWO snapshots for pool_a -> must use ONLY the latest snapshot, never sum both!
    snaps = (
        DexPoolSnapshotInput(
            pool_id=pool_a,
            pool_volume_24h_usd=Decimal("999999"),  # older -> must be ignored
            pool_volume_1h_usd=Decimal("99999"),
            pool_liquidity_usd=Decimal("999999"),
            buys_24h=999,
            sells_24h=1,
            observed_at=T0 - timedelta(minutes=30),
        ),
        DexPoolSnapshotInput(
            pool_id=pool_a,
            pool_volume_24h_usd=Decimal("200000"),  # latest -> included
            pool_volume_1h_usd=Decimal("10000"),
            pool_liquidity_usd=Decimal("500000"),
            buys_24h=60,
            sells_24h=40,
            observed_at=T0 - timedelta(minutes=5),
        ),
        DexPoolSnapshotInput(
            pool_id=pool_b,
            pool_volume_24h_usd=None,  # missing -> excluded, never coerced to 0
            pool_volume_1h_usd=Decimal("5000"),
            pool_liquidity_usd=Decimal("300000"),
            buys_24h=None,  # missing -> excluded from buy_transaction_share
            sells_24h=20,
            observed_at=T0 - timedelta(minutes=10),
        ),
    )

    trades = (
        ObservedTradeInput(
            trade_id=101,
            pool_id=pool_a,
            kind="buy",
            pool_volume_usd=Decimal("25000"),
            is_anomalous=True,  # provider flagged
            tx_from_address="SignerAAA",
            traded_at=T0 - timedelta(hours=1),
        ),
        ObservedTradeInput(
            trade_id=102,
            pool_id=pool_a,
            kind="sell",
            pool_volume_usd=Decimal("50000"),
            is_anomalous=False,  # NOT provider flagged, but SMIP flagged via trade_id=102
            tx_from_address="SignerBBB",
            traded_at=T0 - timedelta(hours=2),
        ),
        ObservedTradeInput(
            trade_id=103,
            pool_id=pool_b,
            kind="buy",
            pool_volume_usd=None,  # missing USD
            is_anomalous=False,
            tx_from_address="SignerAAA",  # duplicate signer
            traded_at=T0 - timedelta(hours=10),  # in 24h, outside 6h
        ),
    )

    holders = (
        HolderRowInput(
            asset_id=asset_sol,
            symbol="SOL",
            subject_type="token_account",
            rank=1,
            pct_supply=Decimal("12.50"),
            is_lp_or_program=True,
            observed_at=T0 - timedelta(hours=2),
        ),
        HolderRowInput(
            asset_id=asset_bonk,
            symbol="BONK",
            subject_type="provider_unclassified",
            rank=1,
            pct_supply=Decimal("20.00"),
            is_lp_or_program=False,
            observed_at=T0 - timedelta(hours=2),
        ),
    )
    supplies = (
        AssetSupplyInput(asset_sol, SOL_MINT_ADDRESS, "SOL", Decimal("1000000")),
        AssetSupplyInput(asset_bonk, "BonkMint", "BONK", Decimal("50000000")),
    )

    res = compute_dex_aggregate_activity(
        DexAggregateInputs(
            as_of=T0,
            monitored_eligible_pools_total=4,
            pool_snapshots=snaps,
            liquidity_anchors_24h=(),
            observed_trades_24h=trades,
            smip_anomalous_trade_ids_24h=frozenset({102}),
            holder_rows=holders,
            asset_supplies=supplies,
            deep_detail_pools_observed_count=2,
        )
    )

    assert res.activity_scope == "dex_aggregate"
    assert res.is_exhaustive is False
    dex = res.metrics_json["dex_aggregate"]
    assert dex["fresh_pools_observed_count"] == 2
    assert dex["total_volume_24h_usd"] == "200000.00"
    assert dex["pools_missing_volume_24h_count"] == 1
    assert dex["total_volume_1h_usd"] == "15000.00"
    assert dex["total_two_sided_liquidity_usd"] == "800000.00"
    assert dex["buy_transaction_share"] == "0.6000"
    assert dex["pools_missing_tx_counts"] == 1

    t24 = res.metrics_json["observed_pool_trades"]["window_24h"]
    assert t24["observed_trade_count"] == 3
    assert t24["trades_missing_usd_count"] == 1
    assert t24["buy_volume_usd"] == "25000.00"
    assert t24["sell_volume_usd"] == "50000.00"
    assert t24["provider_flagged_anomalous_trade_count"] == 1
    assert t24["smip_anomalous_trade_count"] == 1
    assert t24["smip_anomalous_volume_usd"] == "50000.00"
    assert t24["distinct_observed_tx_signers"] == 2
    assert t24["tx_signer_semantics"] == "transaction_signer_or_fee_payer_not_unique_economic_traders"

    t6 = res.metrics_json["observed_pool_trades"]["window_6h"]
    assert t6["observed_trade_count"] == 2

    hs = res.metrics_json["token_holders_and_supply"]
    assert hs["by_subject_type"]["wallet_owner"]["assets_covered_count"] == 0
    assert hs["by_subject_type"]["token_account"]["assets_covered_count"] == 1
    assert hs["by_subject_type"]["token_account"]["lp_or_program_flagged_rows"] == 1
    assert hs["by_subject_type"]["provider_unclassified"]["assets_covered_count"] == 1
    assert hs["supply"]["wsol_mint_is_wrapped_supply_only"] is True


def test_network_telemetry_duration_weighted_tps_partial_and_zero_samples() -> None:
    # Unequal durations: 30s (3000 tx => 100 TPS) + 60s (12000 tx => 200 TPS) + 60s*3 (12000 tx each)
    # Duration-weighted TPS = (3000 + 48000) / (30 + 240) = 51000 / 270 = 188.89
    # Unweighted average would wrongly give (100 + 200*4)/5 = 180.00!
    samples = [
        {"slot": 500, "numTransactions": 3000, "numSlots": 60, "samplePeriodSecs": 30},
        {"slot": 499, "numTransactions": 12000, "numSlots": 120, "samplePeriodSecs": 60},
        {"slot": 498, "numTransactions": 12000, "numSlots": 120, "samplePeriodSecs": 60},
        {"slot": 497, "numTransactions": 12000, "numSlots": 120, "samplePeriodSecs": 60},
        {"slot": 496, "numTransactions": 12000, "numSlots": 120, "samplePeriodSecs": 60},
    ]
    epoch = {
        "epoch": 700,
        "slotIndex": 216000,
        "slotsInEpoch": 432000,
        "absoluteSlot": 300000500,
        "blockHeight": 280000000,
        "transactionCount": 999999999,
    }
    res = compute_network_telemetry(as_of=T0, performance_samples=samples, epoch_info=epoch)
    tp = res.metrics_json["throughput"]
    assert res.is_stale is False
    assert tp["total_tps"] == "188.89"
    assert tp["sample_count"] == 5
    assert tp["total_sample_period_secs"] == 270
    assert tp["total_transactions"] == 51000
    assert tp["latest_sample_slot"] == 500
    assert tp["includes_consensus_vote_transactions"] is True
    assert res.metrics_json["epoch_telemetry"]["epoch_progress_pct"] == "50.00"
    assert "non_vote_tps_deferred" in res.limitations

    # Partial valid samples (2 valid, 1 invalid samplePeriodSecs=0)
    partial = compute_network_telemetry(
        as_of=T0,
        performance_samples=[
            {"slot": 501, "numTransactions": 6000, "numSlots": 120, "samplePeriodSecs": 60},
            {"slot": 500, "numTransactions": 6000, "numSlots": 120, "samplePeriodSecs": 0},
            {"slot": 499, "numTransactions": 3000, "numSlots": 60, "samplePeriodSecs": 30},
        ],
        epoch_info=epoch,
    )
    assert partial.is_stale is False
    assert partial.metrics_json["throughput"]["total_tps"] == "100.00"
    assert partial.metrics_json["throughput"]["sample_count"] == 2
    assert partial.metrics_json["throughput"]["discarded_invalid_sample_count"] == 1
    assert "partial_rpc_performance_samples_2_of_5" in partial.limitations

    # Zero valid samples -> total_tps MUST be None, never "0"
    zero = compute_network_telemetry(
        as_of=T0,
        performance_samples=[{"slot": 500, "numTransactions": 100, "numSlots": 10, "samplePeriodSecs": 0}],
        epoch_info=epoch,
    )
    assert zero.is_stale is True
    assert zero.metrics_json["throughput"]["total_tps"] is None
    assert "zero_valid_rpc_performance_samples" in zero.limitations


# ---------------------------------------------------------------------------
# 3. 60-minute cadence & RPC failure isolation tests
# ---------------------------------------------------------------------------


def test_60m_snapshot_cadence_helper() -> None:
    assert is_snapshot_due(now=T0, latest_computed_at=None) is True
    assert is_snapshot_due(now=T0, latest_computed_at=T0 - timedelta(minutes=59, seconds=59)) is False
    assert is_snapshot_due(now=T0, latest_computed_at=T0 - METRICS_SNAPSHOT_INTERVAL) is True


@pytest.mark.asyncio
async def test_pipeline_metrics_stage_isolates_network_rpc_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing Solana RPC provider must never block sentiment or DEX aggregate persistence."""

    class _DummySession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def commit(self):
            return None

    def _dummy_factory():
        return _DummySession()

    class _FailingRpc:
        async def sol_get_recent_performance_samples(self, limit: int = 5):
            raise RuntimeError("RPC 503 unavailable")

        async def sol_get_epoch_info(self):
            raise RuntimeError("RPC 503 unavailable")

    class _StubSnap:
        def __init__(self, snap_id: int, status: str = "computed"):
            self.id = snap_id
            self.status = status
            self.computed_at = T0

    async def _fake_latest_sent(*args, **kwargs):
        return None

    async def _fake_latest_onchain(*args, **kwargs):
        return None

    async def _fake_persist_sent(*args, **kwargs):
        return _StubSnap(11, "insufficient_data"), True

    async def _fake_persist_dex(*args, **kwargs):
        return _StubSnap(22), True

    monkeypatch.setattr("backend.pipeline.metrics.get_latest_market_sentiment_snapshot", _fake_latest_sent)
    monkeypatch.setattr("backend.pipeline.metrics.get_latest_onchain_activity_snapshot", _fake_latest_onchain)
    monkeypatch.setattr("backend.pipeline.metrics.compute_and_persist_market_sentiment", _fake_persist_sent)
    monkeypatch.setattr("backend.pipeline.metrics.compute_and_persist_dex_aggregate", _fake_persist_dex)

    summary = await run_v2_5_metrics_stage(
        _dummy_factory,  # type: ignore[arg-type]
        as_of=T0,
        rpc_provider=_FailingRpc(),
        current_cycle_detection_succeeded=True,
    )
    assert summary.sentiment_created is True
    assert summary.sentiment_snapshot_id == 11
    assert summary.sentiment_status == "insufficient_data"
    assert summary.dex_aggregate_created is True
    assert summary.dex_aggregate_snapshot_id == 22
    assert summary.network_created is False
    assert summary.network_snapshot_id is None
    assert len(summary.errors) == 1
    assert "onchain_network" in summary.errors[0]


# ---------------------------------------------------------------------------
# 4. Live PostgreSQL end-to-end idempotency test (transactional rollback)
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_c2_engines_persist_idempotently_through_c1_repositories() -> None:
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)

    class _FakeRpcProvider:
        async def sol_get_recent_performance_samples(self, limit: int = 5) -> SolanaRPCResponse:
            return SolanaRPCResponse(
                result=[
                    {"slot": 7000 + i, "numTransactions": 180000, "numSlots": 120, "samplePeriodSecs": 60}
                    for i in range(limit)
                ]
            )

        async def sol_get_epoch_info(self) -> SolanaRPCResponse:
            return SolanaRPCResponse(
                result={
                    "epoch": 750,
                    "slotIndex": 108000,
                    "slotsInEpoch": 432000,
                    "absoluteSlot": 324108000,
                    "blockHeight": 300000000,
                }
            )

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            async with session_factory(bind=conn) as session:
                # 1. Sentiment compute + idempotent re-run in same hour window
                s1, s1_created = await compute_and_persist_market_sentiment(
                    session, as_of=T0, current_cycle_detection_succeeded=True
                )
                s2, s2_created = await compute_and_persist_market_sentiment(
                    session,
                    as_of=T0 + timedelta(minutes=10),
                    current_cycle_detection_succeeded=True,
                )
                assert s1_created is True
                assert s2_created is False
                assert s2.id == s1.id

                # 2. DEX aggregate compute + idempotent re-run in same hour window
                d1, d1_created = await compute_and_persist_dex_aggregate(session, as_of=T0)
                d2, d2_created = await compute_and_persist_dex_aggregate(
                    session, as_of=T0 + timedelta(minutes=10)
                )
                assert d1_created is True
                assert d2_created is False
                assert d2.id == d1.id
                assert d1.is_exhaustive is False

                # 3. Network telemetry compute (offline fake RPC) + idempotent re-run
                rpc = _FakeRpcProvider()
                n1, n1_created = await compute_and_persist_network_telemetry(
                    session, rpc_provider=rpc, as_of=T0  # type: ignore[arg-type]
                )
                n2, n2_created = await compute_and_persist_network_telemetry(
                    session, rpc_provider=rpc, as_of=T0 + timedelta(minutes=10)  # type: ignore[arg-type]
                )
                assert n1_created is True
                assert n2_created is False
                assert n2.id == n1.id
                assert n1.metrics_json["throughput"]["total_tps"] == "3000.00"
                assert n1.metrics_json["epoch_telemetry"]["epoch_progress_pct"] == "25.00"

            await trans.rollback()
    finally:
        await engine.dispose()
