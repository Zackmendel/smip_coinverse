"""Focused unit and PostgreSQL integration tests for V2.2 Checkpoint 1 (Schema, Scoring, Grouping & Scoping)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid
import pytest
from sqlalchemy import delete, select

import backend.models  # noqa: F401
from backend.config import get_database_settings
from backend.db.base import Base
from backend.db.session import create_engine_from_url, create_session_factory
from backend.intelligence.engine import run_intelligence_detection
from backend.intelligence.scoring import (
    ScoringInputs,
    build_event_group_key,
    classify_significance_tier,
    score_detected_event,
)
from backend.intelligence.types import DetectedEvent
from backend.models.intelligence import IntelligenceEvent
from backend.models.registry import Asset, Pool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.repositories.registry import upsert_asset, upsert_dex, upsert_pool
from backend.repositories.snapshots import upsert_pool_snapshot, upsert_token_market_snapshot

TEST_ASSET_MINT = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
TEST_POOL_MONITORED = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"
TEST_POOL_PROBATION = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
TEST_POOL_EXCLUDED = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"
TEST_POOL_INACTIVE = "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv"


# ---------------------------------------------------------------------------
# 1. Schema Metadata & Event Contract Unit Tests
# ---------------------------------------------------------------------------


def test_migration_0011_columns_registered_on_intelligence_events() -> None:
    tbl = Base.metadata.tables["intelligence_events"]
    expected = {
        "significance_score",
        "significance_tier",
        "rule_version",
        "observation_window_start",
        "observation_window_end",
        "event_group_key",
        "confidence_meta",
    }
    assert expected.issubset(set(tbl.c.keys()))


def test_detected_event_validation_rejects_invalid_tier_or_score() -> None:
    now = datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc)
    bad_tier = DetectedEvent(
        event_type="liquidity_shift",
        severity="warning",
        title="t",
        summary="s",
        metrics={},
        dedupe_key="k1",
        detected_at=now,
        significance_tier="high",  # non-canonical tier must be rejected
    )
    with pytest.raises(ValueError, match="Invalid significance_tier"):
        bad_tier.to_db_values()

    bad_score = DetectedEvent(
        event_type="liquidity_shift",
        severity="warning",
        title="t",
        summary="s",
        metrics={},
        dedupe_key="k2",
        detected_at=now,
        significance_score=Decimal("101.00"),
    )
    with pytest.raises(ValueError, match="between 0 and 100"):
        bad_score.to_db_values()


# ---------------------------------------------------------------------------
# 2. Deterministic Significance Scoring Unit Tests
# ---------------------------------------------------------------------------


def test_significance_tier_exact_boundaries() -> None:
    assert classify_significance_tier(Decimal("0.00")) == "detected_condition"
    assert classify_significance_tier(Decimal("49.99")) == "detected_condition"
    assert classify_significance_tier(Decimal("50.00")) == "meaningful_event"
    assert classify_significance_tier(Decimal("74.99")) == "meaningful_event"
    assert classify_significance_tier(Decimal("75.00")) == "report_worthy"
    assert classify_significance_tier(Decimal("100.00")) == "report_worthy"


def test_score_detected_event_normal_and_log_bounded_depth() -> None:
    # Low-severity routine condition with no excess -> detected_condition
    low = score_detected_event(
        ScoringInputs(
            severity="info",
            threshold_ratio=Decimal("1.0"),
            liquidity_usd=Decimal("10000"),
            volume_usd=Decimal("5000"),
            evidence_completeness=Decimal("1.0"),
        )
    )
    assert low.tier == "detected_condition"
    assert Decimal("0.00") <= low.score < Decimal("50.00")

    # Warning with moderate excess & depth -> meaningful_event
    mid = score_detected_event(
        ScoringInputs(
            severity="warning",
            threshold_ratio=Decimal("2.0"),
            liquidity_usd=Decimal("100000"),
            volume_usd=Decimal("50000"),
            evidence_completeness=Decimal("1.0"),
        )
    )
    assert mid.tier == "meaningful_event"
    assert Decimal("50.00") <= mid.score < Decimal("75.00")

    # Critical with strong excess & depth -> report_worthy
    high_1m = score_detected_event(
        ScoringInputs(
            severity="critical",
            threshold_ratio=Decimal("3.0"),
            liquidity_usd=Decimal("1000000"),
            volume_usd=Decimal("1000000"),
            evidence_completeness=Decimal("1.0"),
        )
    )
    high_1b = score_detected_event(
        ScoringInputs(
            severity="critical",
            threshold_ratio=Decimal("3.0"),
            liquidity_usd=Decimal("1000000000"),
            volume_usd=Decimal("1000000000"),
            evidence_completeness=Decimal("1.0"),
        )
    )
    assert high_1m.tier == "report_worthy"
    assert high_1m.score == high_1b.score  # Log cap prevents raw USD domination
    assert high_1m.depth_points == Decimal("15.00")

    # Missing depth (None) adds 0 depth bonus without throwing or inflating
    missing_depth = score_detected_event(
        ScoringInputs(
            severity="warning",
            threshold_ratio=Decimal("2.0"),
            liquidity_usd=None,
            volume_usd=None,
            evidence_completeness=Decimal("0.50"),
        )
    )
    assert missing_depth.depth_points == Decimal("0.00")

    # Verify reported breakdown sums identically to uncapped score and uses pure Decimal (no math.log10/float).
    for res in (low, mid, high_1m, missing_depth):
        assert res.cap_applied is None
        expected_sum = (
            res.severity_points
            + res.excess_points
            + res.depth_points
            + res.completeness_points
            - res.quality_penalty
        )
        assert res.score == expected_sum

    from pathlib import Path

    scoring_src = Path("backend/intelligence/scoring.py").read_text(encoding="utf-8")
    assert "math.log10" not in scoring_src
    assert "float(" not in scoring_src


def test_score_detected_event_quality_guards_stale_incomplete_and_insufficient_history() -> None:
    # Stale critical event is penalized & capped at 49.99 -> detected_condition
    stale = score_detected_event(
        ScoringInputs(
            severity="critical",
            threshold_ratio=Decimal("4.0"),
            liquidity_usd=Decimal("5000000"),
            volume_usd=Decimal("5000000"),
            evidence_completeness=Decimal("1.0"),
            is_stale=True,
        )
    )
    assert stale.score <= Decimal("49.99")
    assert stale.tier == "detected_condition"
    assert stale.cap_applied == "stale_observation_cap"

    # Insufficient baseline history is penalized & capped at 49.99 -> detected_condition
    no_hist = score_detected_event(
        ScoringInputs(
            severity="critical",
            threshold_ratio=Decimal("4.0"),
            liquidity_usd=Decimal("5000000"),
            volume_usd=Decimal("5000000"),
            evidence_completeness=Decimal("1.0"),
            has_sufficient_history=False,
        )
    )
    assert no_hist.score <= Decimal("49.99")
    assert no_hist.tier == "detected_condition"
    assert no_hist.cap_applied == "insufficient_history_cap"

    # Severely incomplete evidence (< 0.50) can never be report_worthy (capped at 69.99)
    incomplete = score_detected_event(
        ScoringInputs(
            severity="critical",
            threshold_ratio=Decimal("4.0"),
            liquidity_usd=Decimal("5000000"),
            volume_usd=Decimal("5000000"),
            evidence_completeness=Decimal("0.40"),
        )
    )
    assert incomplete.score <= Decimal("69.99")
    assert incomplete.tier != "report_worthy"
    assert incomplete.cap_applied == "incomplete_evidence_cap"


# ---------------------------------------------------------------------------
# 3. Deterministic Event Grouping Unit Tests
# ---------------------------------------------------------------------------


def test_build_event_group_key_determinism_and_separation() -> None:
    pool_a = uuid.UUID(int=1)
    pool_b = uuid.UUID(int=2)
    asset_a = uuid.UUID(int=10)
    t1 = datetime(2026, 12, 12, 18, 12, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 12, 18, 49, tzinfo=timezone.utc)
    t_next_hour = datetime(2026, 12, 12, 19, 5, tzinfo=timezone.utc)

    # Correlated trading_activity events on same pool & same 60m UTC bucket share group key.
    k_orderflow = build_event_group_key(
        event_type="orderflow_imbalance", detected_at=t1, pool_id=pool_a
    )
    k_anom = build_event_group_key(
        event_type="anomalous_trade", detected_at=t2, pool_id=pool_a
    )
    assert k_orderflow == k_anom
    assert k_orderflow == f"grp:trading_activity:pool:{pool_a}:2026-12-12T18:00Z"

    # Different pool, different category, different window, or asset scope stay distinct.
    k_other_pool = build_event_group_key(
        event_type="orderflow_imbalance", detected_at=t1, pool_id=pool_b
    )
    k_other_cat = build_event_group_key(
        event_type="liquidity_shift", detected_at=t1, pool_id=pool_a
    )
    k_other_win = build_event_group_key(
        event_type="orderflow_imbalance", detected_at=t_next_hour, pool_id=pool_a
    )
    k_asset = build_event_group_key(
        event_type="aggregated_price_move_1h", detected_at=t1, asset_id=asset_a
    )
    assert len({k_orderflow, k_other_pool, k_other_cat, k_other_win, k_asset}) == 5


# ---------------------------------------------------------------------------
# 4. PostgreSQL Integration Test: Lifecycle Scoping, Enrichment & Idempotency
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_engine_lifecycle_scoping_enrichment_and_idempotency_pg() -> None:
    """Verify eligible/monitored scoping, probation/excluded/inactive exclusion, and token V1 preservation."""
    db_settings = get_database_settings()
    engine = create_engine_from_url(db_settings.require_database_url())
    session_factory = create_session_factory(engine)

    test_pool_addrs = [
        TEST_POOL_MONITORED,
        TEST_POOL_PROBATION,
        TEST_POOL_EXCLUDED,
        TEST_POOL_INACTIVE,
    ]
    created_pool_ids: list[uuid.UUID] = []
    test_asset_id: uuid.UUID | None = None

    try:
        async with session_factory() as session:
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_pool_addrs)))
            await session.execute(delete(Asset).where(Asset.mint_address == TEST_ASSET_MINT))
            await session.commit()

        t_now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        t_prior = t_now - timedelta(hours=1)

        async with session_factory() as session:
            dex = await upsert_dex(session, slug="raydium", name="Raydium")

            # Seed 4 pools with identical +50% ($100k -> $150k) liquidity shift,
            # differing ONLY in monitoring_status.
            specs = [
                (TEST_POOL_MONITORED, "monitored", 1),
                (TEST_POOL_PROBATION, "probation", 3),
                (TEST_POOL_EXCLUDED, "excluded", None),
                (TEST_POOL_INACTIVE, "inactive", None),
            ]
            for addr, status, tier in specs:
                pool = await upsert_pool(
                    session,
                    pool_address=addr,
                    dex_id=dex.id,
                    discovery_source="geckoterminal_trending_pools",
                    discovered_at=t_prior,
                    monitoring_status=status,
                    monitoring_tier=tier,
                )
                created_pool_ids.append(pool.id)
                await upsert_pool_snapshot(
                    session,
                    pool_id=pool.id,
                    pool_base_price_usd=Decimal("1.00"),
                    pool_liquidity_usd=Decimal("100000"),
                    pool_volume_24h_usd=Decimal("80000"),
                    source="onchain",
                    observed_at=t_prior,
                )
                await upsert_pool_snapshot(
                    session,
                    pool_id=pool.id,
                    pool_base_price_usd=Decimal("1.00"),
                    pool_liquidity_usd=Decimal("150000"),
                    pool_volume_24h_usd=Decimal("120000"),
                    source="onchain",
                    observed_at=t_now,
                )

            # Seed an active asset (no eligible pool) with a +25% 1h aggregated price move
            # to prove token-level V1 detectors remain unaffected by pool lifecycle scoping.
            asset = await upsert_asset(
                session,
                mint_address=TEST_ASSET_MINT,
                symbol="TESTV22",
                name="Test V2.2 Token",
                is_active=True,
                discovery_source="geckoterminal_trending_pools",
                discovered_at=t_prior,
            )
            test_asset_id = asset.id
            await upsert_token_market_snapshot(
                session,
                asset_id=asset.id,
                aggregated_price_usd=Decimal("1.00"),
                aggregated_volume_24h_usd=Decimal("500000"),
                source="coingecko",
                observed_at=t_prior,
            )
            await upsert_token_market_snapshot(
                session,
                asset_id=asset.id,
                aggregated_price_usd=Decimal("1.25"),
                aggregated_volume_24h_usd=Decimal("750000"),
                source="coingecko",
                observed_at=t_now,
            )
            await session.commit()

        # Run 1: detection creates enriched events ONLY for monitored pool + active asset.
        run1 = await run_intelligence_detection(session_factory)
        assert run1.errors == ()
        assert run1.events_created >= 2

        async with session_factory() as session:
            pool_events = list(
                (
                    await session.execute(
                        select(IntelligenceEvent).where(
                            IntelligenceEvent.pool_id.in_(created_pool_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            # Only the `monitored` pool emitted a routine liquidity_shift event;
            # probation, excluded, and inactive pools emitted ZERO routine events.
            assert len(pool_events) == 1
            pe = pool_events[0]
            assert pe.pool_id == created_pool_ids[0]
            assert pe.event_type == "liquidity_shift"
            assert pe.significance_score is not None
            assert Decimal("0") <= pe.significance_score <= Decimal("100")
            assert pe.significance_tier in ("detected_condition", "meaningful_event", "report_worthy")
            assert pe.rule_version == "v1"
            assert pe.observation_window_start is not None
            assert pe.observation_window_end is not None
            assert pe.event_group_key is not None
            assert pe.event_group_key.startswith(f"grp:liquidity:pool:{created_pool_ids[0]}:")
            assert "score_breakdown" in pe.confidence_meta
            assert pe.confidence_meta["liquidity_data_state"] == "positive"
            assert pe.confidence_meta["volume_data_state"] == "positive"

            asset_events = list(
                (
                    await session.execute(
                        select(IntelligenceEvent).where(
                            IntelligenceEvent.asset_id == test_asset_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert any(e.event_type == "aggregated_price_move_1h" for e in asset_events)
            ae = next(e for e in asset_events if e.event_type == "aggregated_price_move_1h")
            assert ae.significance_score is not None
            assert ae.significance_tier in ("detected_condition", "meaningful_event", "report_worthy")
            assert ae.rule_version == "v1"
            assert ae.event_group_key is not None
            assert ae.confidence_meta["liquidity_data_state"] == "missing"
            assert ae.confidence_meta["volume_data_state"] == "positive"

        # Run 2: idempotent rerun creates 0 duplicates for the same observations.
        run2 = await run_intelligence_detection(session_factory)
        assert run2.errors == ()
        assert run2.events_created == 0
        assert run2.events_deduplicated >= 2

    finally:
        async with session_factory() as session:
            if created_pool_ids:
                await session.execute(
                    delete(IntelligenceEvent).where(IntelligenceEvent.pool_id.in_(created_pool_ids))
                )
            if test_asset_id is not None:
                await session.execute(
                    delete(IntelligenceEvent).where(IntelligenceEvent.asset_id == test_asset_id)
                )
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_pool_addrs)))
            await session.execute(delete(Asset).where(Asset.mint_address == TEST_ASSET_MINT))
            await session.commit()
        await engine.dispose()
