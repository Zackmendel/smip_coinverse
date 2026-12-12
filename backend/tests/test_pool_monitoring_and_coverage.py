"""Focused unit and PostgreSQL integration tests for V2.1 Checkpoint 2 (Monitoring Scheduler & Coverage)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from types import SimpleNamespace
import uuid
import httpx
import pytest
from sqlalchemy import delete, select

from backend.api.deps import get_engine, get_session
from backend.config import DatabaseSettings, get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs import ALL_JOBS_ORDER, JOB_REGISTRY
from backend.ingestion.jobs.pool_monitoring import (
    run_pool_monitoring_job,
    run_pool_monitoring_locked,
)
from backend.ingestion.pool_lifecycle import PoolLifecyclePolicy
from backend.ingestion.pool_scheduler import (
    POOL_MONITOR_ADVISORY_LOCK_KEY,
    PoolMonitoringPolicy,
    evaluate_tier_assignment,
    plan_monitoring_cycle,
)
from backend.ingestion.runner import run_ingestion_job
from backend.ingestion.watchlist import WatchlistConfig
from backend.main import create_app
from backend.models.onchain import OhlcvCandle, PoolTrade
from backend.models.provenance import IngestionRun
from backend.models.registry import Asset, Pool
from backend.models.snapshots import PoolSnapshot
from backend.pipeline.locks import acquire_pipeline_lock
from backend.pipeline.schedule import DEFAULT_PIPELINE_SCHEDULE
from backend.providers.http import parse_json_decimal
from backend.providers.onchain import MAX_MULTI_POOL_ADDRESSES, OnchainResponse, PoolDetailsBundle
from backend.repositories.coverage import (
    PoolConfiguredLimits,
    PoolCoverageSnapshot,
    PoolDiscoveryCoverage,
    PoolFreshnessAndHealth,
    PoolLifecycleCounts,
    PoolTierCounts,
    collect_pool_coverage,
)
from backend.repositories.registry import upsert_dex, upsert_pool

FIXTURES_DIR = Path("data/fixtures")
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
TEST_MINT_A = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
MON_POOL_1 = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"
MON_POOL_2 = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
MON_POOL_3 = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"
MON_POOL_4 = "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv"
MON_POOL_5 = "2QdhepnKRTLjjSqPL1PtKNwqrUkoLee5Gqs8bvZhRdMv"


def _make_pool(
    *,
    idx: int,
    status: str = "monitored",
    tier: int | None = 2,
    discovery_source: str = "geckoterminal_trending_pools",
    last_observed_at: datetime | None = None,
    last_attempted_at: datetime | None = None,
    next_retry_after: datetime | None = None,
) -> Pool:
    return Pool(
        id=uuid.UUID(int=1000 + idx),
        pool_address=f"PoolAddr{idx:04d}111111111111111111111111111111",
        network="solana",
        discovery_source=discovery_source,
        monitoring_status=status,
        monitoring_tier=tier,
        last_observed_at=last_observed_at,
        last_attempted_at=last_attempted_at,
        next_retry_after=next_retry_after,
        probation_observation_count=0,
        consecutive_failures=0,
    )


def _make_pool_resource(
    pool_address: str,
    *,
    liquidity_usd: str = "300000",
    volume_24h_usd: str = "150000",
    price_usd: str = "1.50",
) -> dict:
    return {
        "id": f"solana_{pool_address}",
        "type": "pool",
        "attributes": {
            "address": pool_address,
            "name": "JUP / USDC",
            "base_token_price_usd": price_usd,
            "quote_token_price_usd": "1.0",
            "reserve_in_usd": liquidity_usd,
            "volume_usd": {"h24": volume_24h_usd, "h1": "10000"},
            "transactions": {"h24": {"buys": 80, "sells": 70}},
            "price_change_percentage": {"h24": "1.2"},
            "pool_created_at": "2026-12-01T00:00:00Z",
        },
        "relationships": {
            "base_token": {"data": {"id": f"solana_{TEST_MINT_A}", "type": "token"}},
            "quote_token": {"data": {"id": f"solana_{USDC_MINT}", "type": "token"}},
            "dex": {"data": {"id": "raydium", "type": "dex"}},
        },
    }


# ---------------------------------------------------------------------------
# 1. Scheduling, Tier Assignment, Reserved Capacity, Borrowing & Fairness Tests
# ---------------------------------------------------------------------------


def test_v1_production_schedule_and_all_jobs_order_unchanged() -> None:
    scheduled_names = [rule.job_name for rule in DEFAULT_PIPELINE_SCHEDULE]
    assert "pool_discovery" not in scheduled_names
    assert "pool_monitoring" not in scheduled_names
    assert "pool_discovery" not in ALL_JOBS_ORDER
    assert "pool_monitoring" not in ALL_JOBS_ORDER
    assert "pool_monitoring" in JOB_REGISTRY


def test_tier_assignment_rules() -> None:
    policy = PoolMonitoringPolicy(
        tier1_min_liquidity_usd=Decimal("250000"),
        tier1_min_volume_24h_usd=Decimal("100000"),
    )
    wl = _make_pool(idx=1, status="monitored", tier=1, discovery_source="watchlist_seed")
    assert (
        evaluate_tier_assignment(
            wl, liquidity_usd=Decimal("1000"), volume_24h_usd=Decimal("100"), policy=policy
        )
        == 1
    )

    high_liq = _make_pool(idx=2, status="eligible", tier=2)
    assert (
        evaluate_tier_assignment(
            high_liq, liquidity_usd=Decimal("300000"), volume_24h_usd=Decimal("120000"), policy=policy
        )
        == 1
    )

    mid_liq = _make_pool(idx=3, status="monitored", tier=2)
    assert (
        evaluate_tier_assignment(
            mid_liq, liquidity_usd=Decimal("50000"), volume_24h_usd=Decimal("20000"), policy=policy
        )
        == 2
    )

    prob = _make_pool(idx=4, status="probation", tier=3)
    assert (
        evaluate_tier_assignment(
            prob, liquidity_usd=Decimal("500000"), volume_24h_usd=Decimal("500000"), policy=policy
        )
        == 3
    )


def test_per_tier_reserved_capacity_and_fair_borrowing() -> None:
    now = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)
    # 1 multi-pool request = 30 total slots; reservations: T1=10, T2=10, T3=10.
    policy = PoolMonitoringPolicy(
        max_multi_pool_requests_per_cycle=1,
        tier1_reserved_slots=10,
        tier2_reserved_slots=10,
        tier3_reserved_slots=10,
        max_deep_details_per_cycle=3,
        tier1_deep_detail_reserved=2,
        tier2_deep_detail_reserved=1,
    )

    # Case A: All tiers overloaded -> each tier gets exactly its reserved 10 slots (T1 cannot starve T2/T3).
    candidates = [
        *[_make_pool(idx=i, status="monitored", tier=1) for i in range(1, 21)],
        *[_make_pool(idx=100 + i, status="eligible", tier=2) for i in range(1, 21)],
        *[_make_pool(idx=200 + i, status="probation", tier=3) for i in range(1, 21)],
    ]
    plan = plan_monitoring_cycle(candidates, now_utc=now, policy=policy)
    assert len(plan.tier1_pools) == 10
    assert len(plan.tier2_pools) == 10
    assert len(plan.tier3_pools) == 10
    assert len(plan.multi_pool_batches) == 1
    assert len(plan.multi_pool_batches[0]) == MAX_MULTI_POOL_ADDRESSES
    assert dict(plan.reserved_allocated_by_tier) == {1: 10, 2: 10, 3: 10}
    assert dict(plan.borrowed_allocated_by_tier) == {1: 0, 2: 0, 3: 0}
    # Deep details: 2 from T1 + 1 from T2; zero from T3 probation.
    assert len(plan.deep_detail_pools) == 3
    assert all(p.monitoring_status != "probation" for p in plan.deep_detail_pools)

    # Case B: T1 has only 2 due pools -> its 8 unused slots are borrowed round-robin by T2 & T3 (4 each).
    candidates_borrow = [
        *[_make_pool(idx=i, status="monitored", tier=1) for i in range(1, 3)],
        *[_make_pool(idx=100 + i, status="eligible", tier=2) for i in range(1, 21)],
        *[_make_pool(idx=200 + i, status="probation", tier=3) for i in range(1, 21)],
    ]
    plan_b = plan_monitoring_cycle(candidates_borrow, now_utc=now, policy=policy)
    assert len(plan_b.tier1_pools) == 2
    assert len(plan_b.tier2_pools) == 14
    assert len(plan_b.tier3_pools) == 14
    assert dict(plan_b.borrowed_allocated_by_tier) == {1: 0, 2: 4, 3: 4}


def test_staleness_rotation_backoff_yielding_and_deterministic_cycles() -> None:
    now = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)
    policy = PoolMonitoringPolicy(
        max_multi_pool_requests_per_cycle=1,
        tier1_reserved_slots=1,
        tier2_reserved_slots=2,
        tier3_reserved_slots=0,
        max_deep_details_per_cycle=1,
        tier1_deep_detail_reserved=0,
        tier2_deep_detail_reserved=1,
    )
    # 4 overdue Tier 2 pools; pool #1 is in backoff -> yields to pools #2, #3, #4.
    p1 = _make_pool(
        idx=1,
        status="monitored",
        tier=2,
        last_observed_at=now - timedelta(hours=3),
        last_attempted_at=now - timedelta(minutes=5),
        next_retry_after=now + timedelta(minutes=10),
    )
    p2 = _make_pool(
        idx=2,
        status="monitored",
        tier=2,
        last_observed_at=now - timedelta(hours=2),
        last_attempted_at=now - timedelta(hours=2),
    )
    p3 = _make_pool(
        idx=3,
        status="monitored",
        tier=2,
        last_observed_at=now - timedelta(hours=1),
        last_attempted_at=now - timedelta(hours=1),
    )
    p4 = _make_pool(
        idx=4,
        status="monitored",
        tier=2,
        last_observed_at=now - timedelta(minutes=45),
        last_attempted_at=now - timedelta(minutes=45),
    )

    # Cap total slots to 2 by using a small policy where only 2 pools can be picked per cycle.
    small_policy = PoolMonitoringPolicy(
        max_multi_pool_requests_per_cycle=1,
        tier1_reserved_slots=1,
        tier2_reserved_slots=2,
        tier3_reserved_slots=1,
        max_deep_details_per_cycle=1,
        tier1_deep_detail_reserved=0,
        tier2_deep_detail_reserved=1,
    )
    # Determinism: same input produces identical ordering.
    plan_1 = plan_monitoring_cycle([p4, p1, p3, p2], now_utc=now, policy=small_policy)
    plan_2 = plan_monitoring_cycle([p2, p3, p4, p1], now_utc=now, policy=small_policy)
    assert [p.id for p in plan_1.tier2_pools] == [p2.id, p3.id, p4.id]
    assert [p.id for p in plan_2.tier2_pools] == [p2.id, p3.id, p4.id]
    assert plan_1.skipped_backoff_count == 1
    assert p1.id not in {p.id for p in plan_1.tier2_pools}

    # Simulate cycle 1 updating p2.last_attempted_at = now -> next cycle rotates p3 ahead of p2.
    p2.last_attempted_at = now
    plan_next = plan_monitoring_cycle([p2, p3, p4], now_utc=now + timedelta(minutes=1), policy=small_policy)
    assert plan_next.tier2_pools[0].id == p3.id
    assert plan_next.deep_detail_pools[0].id == p3.id


# ---------------------------------------------------------------------------
# 2. Offline Coverage API Schema & Empty DB Behavior Test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_coverage_pools_api_empty_db_and_non_exhaustive_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(engine=SimpleNamespace())  # type: ignore[arg-type]

    async def _fake_session():
        yield SimpleNamespace()

    app.dependency_overrides[get_session] = _fake_session
    app.dependency_overrides[get_engine] = lambda: SimpleNamespace()

    now = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)

    async def _fake_collect(_session, *, settings=None):
        return PoolCoverageSnapshot(
            as_of=now,
            lifecycle=PoolLifecycleCounts(0, 0, 0, 0, 0, 0, 0),
            tiers=PoolTierCounts(0, 0, 0, 0),
            discovery=PoolDiscoveryCoverage({}, 0, 0, 0, 0),
            freshness_and_health=PoolFreshnessAndHealth(60, 0, 0, 0, 0, 0, None, None, 0, 0),
            configured_limits=PoolConfiguredLimits(
                ("trending_pools", "new_pools"), 2, 100, 100, 6, 3, 60, 90, 30, 15, 30, 60
            ),
            is_exhaustive=False,
            coverage_note="Bounded Solana pool coverage; non-exhaustive.",
        )

    monkeypatch.setattr("backend.api.routes.coverage.collect_pool_coverage", _fake_collect)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/v1/coverage/pools")

    assert resp.status_code == 200
    body = resp.json()
    assert body["is_exhaustive"] is False
    assert "non-exhaustive" in body["coverage_note"].lower()
    assert body["lifecycle"]["total_pools"] == 0
    assert body["freshness_and_health"]["latest_observation_at"] is None
    assert body["freshness_and_health"]["latest_discovery_at"] is None


# ---------------------------------------------------------------------------
# 3. PostgreSQL Integration Tests (Monitoring Execution, Lock & Coverage API)
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pool_monitoring_partial_responses_concurrency_lock_and_coverage_pg() -> None:
    db_settings = get_database_settings()
    engine = create_engine_from_url(db_settings.require_database_url())
    session_factory = create_session_factory(engine)
    test_addrs = [MON_POOL_1, MON_POOL_2, MON_POOL_3, MON_POOL_4, MON_POOL_5]

    fixture_details = parse_json_decimal(
        (FIXTURES_DIR / "onchain_pool_details_and_trades.json").read_text()
    )

    class _MockMonitoringOnchain:
        def __init__(self) -> None:
            self.multi_calls: list[list[str]] = []
            self.detail_calls: list[str] = []

        async def gt_get_multi_pools(self, network: str = "solana", pool_addresses=None):
            addrs = list(pool_addresses or [])
            assert len(addrs) <= MAX_MULTI_POOL_ADDRESSES
            self.multi_calls.append(addrs)
            # Deliberately OMIT MON_POOL_2 (probation) to test partial provider response handling.
            returned = [
                _make_pool_resource(a, liquidity_usd="300000", volume_24h_usd="150000")
                for a in addrs
                if a != MON_POOL_2
            ]
            return OnchainResponse(data={"data": returned})

        async def gt_get_pool_details(
            self,
            network: str = "solana",
            pool_address: str = "",
            timeframe: str = "hour",
            aggregate: int = 1,
        ):
            self.detail_calls.append(pool_address)
            pool_info_res = _make_pool_resource(pool_address)
            trimmed_ohlcv = {
                "data": {
                    "id": fixture_details["ohlcv"]["data"]["data"]["id"],
                    "type": "ohlcv_request_response",
                    "attributes": {
                        "ohlcv_list": fixture_details["ohlcv"]["data"]["data"]["attributes"]["ohlcv_list"][:2],
                    },
                }
            }
            trimmed_trades = {"data": fixture_details["trades"]["data"]["data"][:2]}
            return PoolDetailsBundle(
                pool_info=OnchainResponse(data={"data": pool_info_res}),
                ohlcv=OnchainResponse(data=trimmed_ohlcv),
                trades=OnchainResponse(data=trimmed_trades),
            )

    try:
        async with session_factory() as session:
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_addrs)))
            await session.commit()

        stale_time = datetime.now(timezone.utc) - timedelta(hours=3)
        async with session_factory() as session:
            dex = await upsert_dex(session, slug="raydium", name="Raydium")

            # MON_POOL_1: eligible Tier 2 pool (will be monitored, promoted to monitored + Tier 1, & deep-detailed).
            p1 = await upsert_pool(
                session,
                pool_address=MON_POOL_1,
                dex_id=dex.id,
                discovery_source="geckoterminal_trending_pools",
                discovered_at=stale_time,
                monitoring_status="eligible",
                monitoring_tier=2,
            )
            p1.last_observed_at = stale_time
            p1.last_attempted_at = stale_time
            p1.consecutive_failures = 2

            # MON_POOL_2: probation Tier 3 pool (omitted from provider batch -> failure/backoff, NOT zero liquidity,
            # last_observed_at unchanged, probation_observation_count unchanged).
            p2 = await upsert_pool(
                session,
                pool_address=MON_POOL_2,
                dex_id=dex.id,
                discovery_source="geckoterminal_new_pools",
                discovered_at=stale_time,
                monitoring_status="probation",
                monitoring_tier=3,
            )
            p2.probation_started_at = stale_time
            p2.probation_expires_at = datetime.now(timezone.utc) + timedelta(hours=40)
            p2.probation_observation_count = 1
            p2.last_observed_at = stale_time
            p2.last_attempted_at = stale_time

            # MON_POOL_3: excluded pool (must remain untouched).
            p3 = await upsert_pool(
                session,
                pool_address=MON_POOL_3,
                dex_id=dex.id,
                discovery_source="geckoterminal_new_pools",
                discovered_at=stale_time,
                monitoring_status="excluded",
                monitoring_tier=None,
            )
            p3.exclusion_reason = "unsupported_dex"

            # MON_POOL_4: inactive pool (must remain untouched).
            p4 = await upsert_pool(
                session,
                pool_address=MON_POOL_4,
                dex_id=dex.id,
                discovery_source="geckoterminal_trending_pools",
                discovered_at=stale_time,
                monitoring_status="inactive",
                monitoring_tier=None,
            )
            p4.low_activity_since = stale_time
            await session.commit()

        mock_onchain = _MockMonitoringOnchain()
        mon_policy = PoolMonitoringPolicy(
            max_multi_pool_requests_per_cycle=2,
            max_deep_details_per_cycle=2,
            tier1_deep_detail_reserved=1,
            tier2_deep_detail_reserved=1,
        )
        life_policy = PoolLifecyclePolicy()
        ctx = IngestionContext(
            session_factory=session_factory,
            watchlist=WatchlistConfig(schema_version=1, network="solana", assets=(), pools=()),
            onchain=mock_onchain,
            pool_monitoring_policy=mon_policy,
            pool_lifecycle_policy=life_policy,
        )

        # 1. Verify PostgreSQL advisory lock blocks overlapping concurrent execution.
        async with acquire_pipeline_lock(engine, lock_key=POOL_MONITOR_ADVISORY_LOCK_KEY) as held:
            assert held is True
            acquired_2, summary_2 = await run_pool_monitoring_locked(engine, ctx)
            assert acquired_2 is False
            assert summary_2 is None
            assert mock_onchain.multi_calls == []

        # 2. Run locked monitoring cycle now that lock is free.
        acquired, summary = await run_pool_monitoring_locked(engine, ctx)
        assert acquired is True
        assert summary is not None
        assert summary.status == "success"

        # Tier 3 probation pool must NEVER receive deep-detail calls.
        assert MON_POOL_2 not in mock_onchain.detail_calls

        async with session_factory() as session:
            r1 = (await session.execute(select(Pool).where(Pool.pool_address == MON_POOL_1))).scalar_one()
            r2 = (await session.execute(select(Pool).where(Pool.pool_address == MON_POOL_2))).scalar_one()
            r3 = (await session.execute(select(Pool).where(Pool.pool_address == MON_POOL_3))).scalar_one()
            r4 = (await session.execute(select(Pool).where(Pool.pool_address == MON_POOL_4))).scalar_one()

            # MON_POOL_1: promoted eligible -> monitored, Tier 1 (300k liq / 150k vol), failures reset.
            assert r1.monitoring_status == "monitored"
            assert r1.monitoring_tier == 1
            assert r1.consecutive_failures == 0
            assert r1.next_retry_after is None
            assert r1.last_observed_at is not None and r1.last_observed_at > stale_time

            # MON_POOL_2 (absent in batch): NO zero-liquidity snapshot, last_observed_at & probation count untouched,
            # backoff set, remains in probation.
            snaps_p2 = (
                await session.execute(select(PoolSnapshot).where(PoolSnapshot.pool_id == r2.id))
            ).scalars().all()
            assert snaps_p2 == []
            assert r2.monitoring_status == "probation"
            assert r2.probation_observation_count == 1
            assert r2.last_observed_at == stale_time
            assert r2.consecutive_failures == 1
            assert r2.next_retry_after is not None and r2.next_retry_after > datetime.now(timezone.utc)
            assert r2.last_failure_reason == "provider_pool_missing_in_batch"

            # MON_POOL_3 & MON_POOL_4: excluded and inactive preserved untouched.
            assert r3.monitoring_status == "excluded"
            assert r3.exclusion_reason == "unsupported_dex"
            assert r4.monitoring_status == "inactive"
            assert r4.low_activity_since == stale_time

            # 3. Verify live PostgreSQL coverage service & FastAPI endpoint.
            cov = await collect_pool_coverage(session, settings=db_settings)
            assert cov.lifecycle.total_pools >= 4
            assert cov.lifecycle.excluded >= 1
            assert cov.lifecycle.inactive >= 1
            assert cov.lifecycle.probation >= 1
            assert cov.lifecycle.monitored >= 1
            assert cov.freshness_and_health.under_retry_backoff >= 1
            assert cov.freshness_and_health.with_consecutive_failures >= 1
            assert cov.is_exhaustive is False
            assert "geckoterminal_trending_pools" in cov.discovery.by_source

        app = create_app(engine=engine, settings=db_settings)
        app.state.engine = engine
        app.state.session_factory = session_factory
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            api_resp = await client.get("/api/v1/coverage/pools")
        assert api_resp.status_code == 200
        api_body = api_resp.json()
        assert api_body["is_exhaustive"] is False
        assert api_body["lifecycle"]["total_pools"] >= 4
        assert api_body["freshness_and_health"]["under_retry_backoff"] >= 1

    finally:
        async with session_factory() as session:
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_addrs)))
            await session.execute(
                delete(IngestionRun).where(IngestionRun.job_name == "pool_monitoring")
            )
            await session.commit()
        await engine.dispose()
