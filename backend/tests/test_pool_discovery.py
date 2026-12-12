"""Focused unit and PostgreSQL integration tests for V2.1 Checkpoint 1 (Pool Discovery Foundation)."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import subprocess
import sys
import uuid
import httpx
import pytest
from sqlalchemy import delete, select, text

import backend.models  # noqa: F401
from backend.config import DatabaseSettings, Settings, get_database_settings
from backend.db.base import Base
from backend.db.session import create_engine_from_url, create_session_factory
from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs import JOB_REGISTRY
from backend.ingestion.jobs.pool_discovery import run_pool_discovery_job
from backend.ingestion.pool_lifecycle import (
    PoolDiscoveryConfig,
    PoolLifecyclePolicy,
    apply_probation_entry,
    build_selectable_pools_query,
    compute_retry_backoff,
    count_active_probation_pools,
    decode_base58,
    evaluate_eligibility_metrics,
    evaluate_pool_after_successful_observation,
    evict_expired_probation_pools,
    is_pool_selectable_for_attempt,
    is_valid_solana_address,
    reactivate_inactive_pool,
    record_pool_observation_failure,
    record_pool_observation_success,
    validate_pool_structure,
)
from backend.ingestion.runner import run_ingestion_job
from backend.ingestion.watchlist import WatchlistAsset, WatchlistConfig, WatchlistPool
from backend.models.provenance import IngestionRun, RawApiResponse
from backend.models.registry import Asset, Dex, Pool, TokenPool
from backend.models.snapshots import PoolSnapshot
from backend.providers.onchain import (
    DEFAULT_DISCOVERY_PAGE_SIZE,
    MAX_DISCOVERY_PAGES,
    MAX_MULTI_POOL_ADDRESSES,
    OnchainProvider,
    OnchainResponse,
)
from backend.repositories.registry import upsert_dex, upsert_pool

# Valid Base58 Solana addresses for offline/integration tests (distinct from seeded watchlist).
SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
TEST_MINT_A = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
TEST_MINT_B = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
TEST_POOL_1 = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"
TEST_POOL_2 = "8sLbNZoA1cfnvMJLPfp98ZLAnFSYCFApfJKMbiXNLwxj"
TEST_POOL_3 = "Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"
TEST_POOL_4 = "3ucNos4NbumPLZNWztqGHNFFgkHeRMBQAVemeeomsUxv"


def _make_pool_resource(
    pool_address: str,
    *,
    name: str = "JUP / USDC",
    base_mint: str = TEST_MINT_A,
    quote_mint: str = USDC_MINT,
    dex_slug: str = "raydium",
    price_usd: str | None = "1.25",
    liquidity_usd: str | None = "50000",
    volume_24h_usd: str | None = "25000",
    buys_24h: int | None = 40,
    sells_24h: int | None = 35,
) -> dict:
    return {
        "id": f"solana_{pool_address}",
        "type": "pool",
        "attributes": {
            "address": pool_address,
            "name": name,
            "base_token_price_usd": price_usd,
            "quote_token_price_usd": "1.0",
            "reserve_in_usd": liquidity_usd,
            "volume_usd": {"h24": volume_24h_usd, "h1": "1500"},
            "transactions": {"h24": {"buys": buys_24h, "sells": sells_24h}},
            "price_change_percentage": {"h24": "2.5"},
            "pool_created_at": "2026-12-01T00:00:00Z",
        },
        "relationships": {
            "base_token": {"data": {"id": f"solana_{base_mint}", "type": "token"}},
            "quote_token": {"data": {"id": f"solana_{quote_mint}", "type": "token"}},
            "dex": {"data": {"id": dex_slug, "type": "dex"}},
        },
    }


def _make_in_memory_pool(
    *,
    pool_address: str = TEST_POOL_1,
    monitoring_status: str = "discovered",
    monitoring_tier: int | None = None,
) -> Pool:
    return Pool(
        id=uuid.uuid4(),
        pool_address=pool_address,
        network="solana",
        monitoring_status=monitoring_status,
        monitoring_tier=monitoring_tier,
        probation_observation_count=0,
        consecutive_failures=0,
    )


# ---------------------------------------------------------------------------
# 1. Schema Metadata & Registry Registration Unit Tests
# ---------------------------------------------------------------------------


def test_migration_0009_columns_and_constraints_registered_on_models() -> None:
    pools_tbl = Base.metadata.tables["pools"]
    expected_pool_cols = {
        "discovery_source",
        "discovered_at",
        "monitoring_status",
        "monitoring_tier",
        "exclusion_reason",
        "probation_started_at",
        "probation_expires_at",
        "probation_observation_count",
        "low_activity_since",
        "last_observed_at",
        "last_attempted_at",
        "next_retry_after",
        "consecutive_failures",
        "last_failure_at",
        "last_failure_reason",
    }
    assert expected_pool_cols.issubset(set(pools_tbl.c.keys()))

    assets_tbl = Base.metadata.tables["assets"]
    assert {"discovery_source", "discovered_at", "is_watchlist"}.issubset(set(assets_tbl.c.keys()))
    assert "pool_discovery" in JOB_REGISTRY


def test_migration_0009_is_self_contained_without_seed_file_dependency() -> None:
    mig_path = Path("database/migrations/versions/0009_pool_discovery_and_coverage.py")
    src = mig_path.read_text(encoding="utf-8")
    assert "watchlist.json" not in src
    assert SOL_MINT in src
    assert USDC_MINT in src
    assert "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2" in src


def test_discovery_config_bounds_enforced_by_settings() -> None:
    cfg = DatabaseSettings(_env_file=None)
    assert 1 <= cfg.pool_discovery_max_pages <= MAX_DISCOVERY_PAGES
    assert cfg.pool_discovery_max_results >= 1
    assert cfg.pool_probation_max_pools >= 1


# ---------------------------------------------------------------------------
# 2. Provider Pagination, Bounds & Duplicate Handling Unit Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gt_discover_pools_paginated_bounds_and_deduplication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COINGECKO_API_KEY", "test-key")
    monkeypatch.setenv("SOLANA_RPC_URL", "https://api.mainnet.solana.com")
    settings = Settings(_env_file=None)

    requested_pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page", "1")
        requested_pages.append(page)
        if page == "1":
            # Return a full page (20 items) so pagination continues to page 2.
            items = [_make_pool_resource(f"11111111111111111111111111111111{i:02d}") for i in range(DEFAULT_DISCOVERY_PAGE_SIZE)]
            return httpx.Response(200, json={"data": items})
        if page == "2":
            # Include 1 duplicate from page 1 + 2 new pools (short page -> stops before page 3).
            items = [
                _make_pool_resource("1111111111111111111111111111111100"),
                _make_pool_resource(TEST_POOL_1),
                _make_pool_resource(TEST_POOL_2),
            ]
            return httpx.Response(200, json={"data": items})
        return httpx.Response(200, json={"data": []})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = OnchainProvider(settings, client=client)
        result = await provider.gt_discover_pools_paginated(
            network="solana",
            endpoint_type="trending_pools",
            max_pages=3,
            max_results=50,
        )

    assert requested_pages == ["1", "2"]
    assert len(result.pages) == 2
    assert result.duplicates_skipped == 1
    assert len(result.entries) == DEFAULT_DISCOVERY_PAGE_SIZE + 2
    assert result.truncated_by_max_results is False
    assert result.truncated_by_max_pages is False
    assert result.entries[-1].page == 2


@pytest.mark.asyncio
async def test_gt_discover_pools_paginated_respects_max_results_and_max_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COINGECKO_API_KEY", "test-key")
    monkeypatch.setenv("SOLANA_RPC_URL", "https://api.mainnet.solana.com")
    settings = Settings(_env_file=None)

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        items = [
            _make_pool_resource(f"222222222222222222222222222222{page:02d}{i:02d}")
            for i in range(DEFAULT_DISCOVERY_PAGE_SIZE)
        ]
        return httpx.Response(200, json={"data": items})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        provider = OnchainProvider(settings, client=client)

        res_capped = await provider.gt_discover_pools_paginated(
            network="solana",
            endpoint_type="new_pools",
            max_pages=3,
            max_results=25,
        )
        assert len(res_capped.entries) == 25
        assert len(res_capped.pages) == 2
        assert res_capped.truncated_by_max_results is True

        res_page_capped = await provider.gt_discover_pools_paginated(
            network="solana",
            endpoint_type="pools",
            max_pages=2,
            max_results=100,
        )
        assert len(res_page_capped.pages) == 2
        assert len(res_page_capped.entries) == 40
        assert res_page_capped.truncated_by_max_pages is True

        with pytest.raises(ValueError, match="max_pages"):
            await provider.gt_discover_pools_paginated(max_pages=MAX_DISCOVERY_PAGES + 1)

        with pytest.raises(ValueError, match="at most 30"):
            await provider.gt_get_multi_pools(
                pool_addresses=[f"addr{i}" for i in range(MAX_MULTI_POOL_ADDRESSES + 1)]
            )


# ---------------------------------------------------------------------------
# 3. Structural Validation, Probation, Eligibility & Retry/Backoff Unit Tests
# ---------------------------------------------------------------------------


def test_solana_base58_decode_and_32_byte_pubkey_validation() -> None:
    # Valid 32-byte Solana addresses (System Program all-zeros and real mints/pools).
    system_program = "1" * 32
    assert decode_base58(system_program) == b"\x00" * 32
    assert is_valid_solana_address(system_program) is True
    assert is_valid_solana_address(SOL_MINT) is True
    assert is_valid_solana_address(USDC_MINT) is True
    assert is_valid_solana_address(TEST_POOL_1) is True

    # Invalid Base58 characters ('0', 'O', 'I', 'l').
    assert decode_base58("0" + "1" * 31) is None
    assert is_valid_solana_address("0" + "1" * 31) is False
    assert is_valid_solana_address("O" + "1" * 31) is False
    assert is_valid_solana_address("I" + "1" * 31) is False
    assert is_valid_solana_address("l" + "1" * 31) is False

    # Valid Base58 alphabet & string length 32..44, but INVALID decoded byte length (!= 32 bytes).
    assert len(decode_base58("1" * 33) or b"") == 33
    assert is_valid_solana_address("1" * 33) is False  # 33 zero bytes
    assert len(decode_base58("z" * 44) or b"") == 33
    assert is_valid_solana_address("z" * 44) is False  # 33-byte overflow
    assert len(decode_base58("2" * 32) or b"") < 32
    assert is_valid_solana_address("2" * 32) is False  # < 32 bytes

    policy = PoolLifecyclePolicy()
    assert validate_pool_structure(
        pool_address="z" * 44,
        base_mint=SOL_MINT,
        quote_mint=USDC_MINT,
        dex_slug="raydium",
        policy=policy,
    ) == (False, "invalid_pool_address")
    assert validate_pool_structure(
        pool_address=TEST_POOL_1,
        base_mint="1" * 33,
        quote_mint=USDC_MINT,
        dex_slug="raydium",
        policy=policy,
    ) == (False, "invalid_token_mint")


def test_structural_validation_and_missing_metrics_rules() -> None:
    policy = PoolLifecyclePolicy(excluded_dex_slugs=frozenset({"broken-dex"}))

    assert validate_pool_structure(
        pool_address=TEST_POOL_1,
        base_mint=TEST_MINT_A,
        quote_mint=USDC_MINT,
        dex_slug="raydium",
        policy=policy,
    ) == (True, None)

    assert validate_pool_structure(
        pool_address="not-valid",
        base_mint=TEST_MINT_A,
        quote_mint=USDC_MINT,
        dex_slug="raydium",
        policy=policy,
    ) == (False, "invalid_pool_address")

    assert validate_pool_structure(
        pool_address=TEST_POOL_1,
        base_mint=TEST_MINT_A,
        quote_mint=TEST_MINT_A,
        dex_slug="raydium",
        policy=policy,
    ) == (False, "identical_base_quote_mint")

    assert validate_pool_structure(
        pool_address=TEST_POOL_1,
        base_mint=TEST_MINT_A,
        quote_mint=USDC_MINT,
        dex_slug="broken-dex",
        policy=policy,
    ) == (False, "unsupported_dex")

    # Missing metrics must be distinguished from confirmed sub-threshold values.
    meets, complete, reason = evaluate_eligibility_metrics(
        base_price_usd=None,
        liquidity_usd=None,
        volume_24h_usd=None,
        buys_24h=None,
        sells_24h=None,
        policy=policy,
    )
    assert meets is False
    assert complete is False
    assert reason == "missing_required_metrics"


def test_probation_accumulation_promotion_and_expiry() -> None:
    policy = PoolLifecyclePolicy(
        probation_min_observations=3,
        probation_min_span_minutes=60,
        probation_max_hours=24,
        min_liquidity_usd=Decimal("10000"),
        min_volume_24h_usd=Decimal("5000"),
    )
    t0 = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
    pool = _make_in_memory_pool()

    apply_probation_entry(pool, now_utc=t0, observed_at=t0, policy=policy)
    assert pool.monitoring_status == "probation"
    assert pool.monitoring_tier == 3
    assert pool.probation_observation_count == 1
    assert pool.probation_expires_at == t0 + timedelta(hours=24)

    # Observation 2 at +30m: insufficient count & span -> stays in probation.
    t1 = t0 + timedelta(minutes=30)
    outcome = evaluate_pool_after_successful_observation(
        pool,
        observed_at=t1,
        attempted_at=t1,
        base_price_usd=Decimal("1.5"),
        liquidity_usd=Decimal("25000"),
        volume_24h_usd=Decimal("12000"),
        buys_24h=20,
        sells_24h=15,
        policy=policy,
    )
    assert outcome == "probation_accumulating"
    assert pool.monitoring_status == "probation"
    assert pool.probation_observation_count == 2

    # Observation 3 at +65m: meets count (3), span (65m >= 60m), and thresholds -> promoted!
    t2 = t0 + timedelta(minutes=65)
    outcome = evaluate_pool_after_successful_observation(
        pool,
        observed_at=t2,
        attempted_at=t2,
        base_price_usd=Decimal("1.5"),
        liquidity_usd=Decimal("25000"),
        volume_24h_usd=Decimal("12000"),
        buys_24h=20,
        sells_24h=15,
        policy=policy,
    )
    assert outcome == "promoted_to_eligible"
    assert pool.monitoring_status == "eligible"
    assert pool.monitoring_tier == 2

    # Separate pool: expires after 24h without meeting liquidity floor -> excluded.
    weak_pool = _make_in_memory_pool(pool_address=TEST_POOL_2)
    apply_probation_entry(weak_pool, now_utc=t0, observed_at=t0, policy=policy)
    t_exp = t0 + timedelta(hours=25)
    exp_outcome = evaluate_pool_after_successful_observation(
        weak_pool,
        observed_at=t_exp,
        attempted_at=t_exp,
        base_price_usd=Decimal("0.01"),
        liquidity_usd=Decimal("500"),
        volume_24h_usd=Decimal("100"),
        buys_24h=1,
        sells_24h=1,
        policy=policy,
    )
    assert exp_outcome == "probation_expired"
    assert weak_pool.monitoring_status == "excluded"
    assert weak_pool.exclusion_reason == "probation_expired_below_threshold"


def test_retry_backoff_and_genuine_inactivity_separation() -> None:
    policy = PoolLifecyclePolicy(
        retry_base_backoff_minutes=15,
        retry_max_backoff_minutes=120,
        inactivity_grace_hours=24,
        min_liquidity_usd=Decimal("10000"),
        min_volume_24h_usd=Decimal("5000"),
    )
    assert compute_retry_backoff(1, policy) == timedelta(minutes=15)
    assert compute_retry_backoff(2, policy) == timedelta(minutes=30)
    assert compute_retry_backoff(3, policy) == timedelta(minutes=60)
    assert compute_retry_backoff(4, policy) == timedelta(minutes=120)
    assert compute_retry_backoff(8, policy) == timedelta(minutes=120)

    t0 = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
    pool = _make_in_memory_pool(monitoring_status="monitored", monitoring_tier=1)
    pool.last_observed_at = t0

    # Simulate backoff active -> pool yields capacity without becoming inactive/excluded.
    pool.last_attempted_at = t0 + timedelta(minutes=15)
    pool.consecutive_failures = 2
    pool.next_retry_after = t0 + timedelta(minutes=45)
    assert is_pool_selectable_for_attempt(pool, now_utc=t0 + timedelta(minutes=30)) is False
    assert is_pool_selectable_for_attempt(pool, now_utc=t0 + timedelta(minutes=45)) is True
    assert pool.monitoring_status == "monitored"

    # Missing metrics on a monitored pool must NOT start inactivity grace period.
    t1 = t0 + timedelta(hours=1)
    outcome_missing = evaluate_pool_after_successful_observation(
        pool,
        observed_at=t1,
        attempted_at=t1,
        base_price_usd=None,
        liquidity_usd=None,
        volume_24h_usd=None,
        buys_24h=None,
        sells_24h=None,
        policy=policy,
    )
    assert outcome_missing == "observed_incomplete_metrics"
    assert pool.consecutive_failures == 0
    assert pool.next_retry_after is None
    assert pool.low_activity_since is None
    assert pool.monitoring_status == "monitored"

    # Confirmed low activity starts grace period, then marks inactive only after grace period elapses.
    t2 = t0 + timedelta(hours=2)
    assert (
        evaluate_pool_after_successful_observation(
            pool,
            observed_at=t2,
            attempted_at=t2,
            base_price_usd=Decimal("1.0"),
            liquidity_usd=Decimal("100"),
            volume_24h_usd=Decimal("50"),
            buys_24h=1,
            sells_24h=0,
            policy=policy,
        )
        == "low_activity_started"
    )
    assert pool.monitoring_status == "monitored"
    assert pool.low_activity_since == t2

    t3 = t2 + timedelta(hours=25)
    assert (
        evaluate_pool_after_successful_observation(
            pool,
            observed_at=t3,
            attempted_at=t3,
            base_price_usd=Decimal("1.0"),
            liquidity_usd=Decimal("100"),
            volume_24h_usd=Decimal("50"),
            buys_24h=1,
            sells_24h=0,
            policy=policy,
        )
        == "marked_inactive"
    )
    assert pool.monitoring_status == "inactive"
    assert pool.monitoring_tier is None


# ---------------------------------------------------------------------------
# 4. PostgreSQL Integration Tests (Idempotency, Probation Bounds & Backoff)
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pool_discovery_job_idempotency_probation_bounds_and_backoff_pg() -> None:
    db_settings = get_database_settings()
    engine = create_engine_from_url(db_settings.require_database_url())
    session_factory = create_session_factory(engine)

    test_pool_addrs = [TEST_POOL_1, TEST_POOL_2, TEST_POOL_3, TEST_POOL_4]
    test_mints = [TEST_MINT_A, TEST_MINT_B]

    class _FakeOnchainProvider:
        def __init__(self, payloads_by_source: dict[str, list[dict]]) -> None:
            self._payloads = payloads_by_source

        async def gt_discover_pools_paginated(
            self,
            *,
            network: str = "solana",
            endpoint_type: str = "trending_pools",
            query: str | None = None,
            max_pages: int = 2,
            max_results: int = 100,
            pacer=None,
        ):
            from backend.providers.onchain import (
                DiscoveryPageResult,
                DiscoveryResourceEntry,
                PaginatedPoolDiscoveryResult,
            )

            items = self._payloads.get(endpoint_type, [])
            resp = OnchainResponse(data={"data": items})
            entries = tuple(
                DiscoveryResourceEntry(
                    pool_address=it["attributes"]["address"],
                    page=1,
                    resource=it,
                )
                for it in items
            )
            return PaginatedPoolDiscoveryResult(
                network=network,
                endpoint_type=endpoint_type,
                pages=(
                    DiscoveryPageResult(
                        page=1,
                        endpoint=f"GET /onchain/networks/{network}/{endpoint_type}",
                        request_params={"page": 1},
                        response=resp,
                        items_returned=len(items),
                    ),
                ),
                entries=entries,
                duplicates_skipped=0,
                truncated_by_max_results=False,
                truncated_by_max_pages=False,
            )

    try:
        # Clean up any prior test records.
        async with session_factory() as session:
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_pool_addrs)))
            await session.execute(delete(Asset).where(Asset.mint_address.in_(test_mints)))
            await session.commit()

        # Pre-create an existing V1-style monitored pool with a newer observation timestamp
        # and an already-expired probation pool to verify eviction frees capacity.
        future_obs = datetime.now(timezone.utc) + timedelta(hours=2)
        past_exp = datetime.now(timezone.utc) - timedelta(hours=1)
        async with session_factory() as session:
            dex = await upsert_dex(session, slug="raydium", name="Raydium")
            v1_pool = await upsert_pool(
                session,
                pool_address=TEST_POOL_3,
                dex_id=dex.id,
                network="solana",
                name="V1 Monitored Pool",
                discovery_source="watchlist_seed",
                discovered_at=past_exp,
                monitoring_status="monitored",
                monitoring_tier=1,
            )
            v1_pool.last_observed_at = future_obs
            v1_pool.last_attempted_at = future_obs

            expired_pool = await upsert_pool(
                session,
                pool_address=TEST_POOL_4,
                dex_id=dex.id,
                network="solana",
                name="Expired Probation Pool",
                discovery_source="geckoterminal_new_pools",
                discovered_at=past_exp - timedelta(hours=48),
                monitoring_status="probation",
                monitoring_tier=3,
            )
            expired_pool.probation_started_at = past_exp - timedelta(hours=48)
            expired_pool.probation_expires_at = past_exp
            await session.commit()

        # Bound probation capacity to 1 slot (after expired pool is evicted):
        # TEST_POOL_1 should enter probation; TEST_POOL_2 should remain `discovered` (capacity full);
        # TEST_POOL_3 (existing monitored with newer observation) must keep status='monitored' and future_obs!
        policy = PoolLifecyclePolicy(max_probation_pools=1, probation_max_hours=48)
        disc_cfg = PoolDiscoveryConfig(sources=("trending_pools",), max_pages=1, max_results=20)
        fake_onchain = _FakeOnchainProvider(
            {
                "trending_pools": [
                    _make_pool_resource(TEST_POOL_1, base_mint=TEST_MINT_A, quote_mint=USDC_MINT),
                    _make_pool_resource(TEST_POOL_2, base_mint=TEST_MINT_B, quote_mint=USDC_MINT),
                    _make_pool_resource(TEST_POOL_3, base_mint=TEST_MINT_A, quote_mint=USDC_MINT),
                ]
            }
        )
        watchlist = WatchlistConfig(schema_version=1, network="solana", assets=(), pools=())
        ctx = IngestionContext(
            session_factory=session_factory,
            watchlist=watchlist,
            onchain=fake_onchain,
            pool_discovery_config=disc_cfg,
            pool_lifecycle_policy=policy,
        )

        summary = await run_ingestion_job(
            ctx,
            job_name="pool_discovery",
            source="onchain",
            job_fn=run_pool_discovery_job,
        )
        assert summary.status == "success"
        assert summary.requests_made == 1
        assert summary.records_written == 3

        async with session_factory() as session:
            p1 = (await session.execute(select(Pool).where(Pool.pool_address == TEST_POOL_1))).scalar_one()
            p2 = (await session.execute(select(Pool).where(Pool.pool_address == TEST_POOL_2))).scalar_one()
            p3 = (await session.execute(select(Pool).where(Pool.pool_address == TEST_POOL_3))).scalar_one()
            p4 = (await session.execute(select(Pool).where(Pool.pool_address == TEST_POOL_4))).scalar_one()

            # Expired probation pool evicted to excluded.
            assert p4.monitoring_status == "excluded"
            assert p4.exclusion_reason == "probation_expired_below_threshold"

            # TEST_POOL_1 claimed the 1 bounded probation slot.
            assert p1.monitoring_status == "probation"
            assert p1.monitoring_tier == 3
            assert p1.discovery_source == "geckoterminal_trending_pools"
            assert p1.probation_observation_count == 1
            assert await count_active_probation_pools(session) == 1

            # TEST_POOL_2 registered as discovered without exceeding probation capacity.
            assert p2.monitoring_status == "discovered"
            assert p2.monitoring_tier is None

            # Existing V1 monitored pool preserved status, provenance, and newer last_observed_at.
            assert p3.monitoring_status == "monitored"
            assert p3.monitoring_tier == 1
            assert p3.discovery_source == "watchlist_seed"
            assert p3.last_observed_at == future_obs

            # Record a transient provider failure on p1 -> must NOT update last_observed_at
            # and must yield fairness selection to other pools during backoff.
            orig_obs = p1.last_observed_at
            fail_time = datetime.now(timezone.utc)
            await record_pool_observation_failure(
                session,
                pool_id=p1.id,
                attempted_at=fail_time,
                failure_reason="HTTP 503 upstream timeout",
                policy=policy,
            )
            await session.commit()

            p1_after_fail = (await session.execute(select(Pool).where(Pool.id == p1.id))).scalar_one()
            assert p1_after_fail.monitoring_status == "probation"
            assert p1_after_fail.last_observed_at == orig_obs
            assert p1_after_fail.last_attempted_at == fail_time
            assert p1_after_fail.consecutive_failures == 1
            assert p1_after_fail.next_retry_after is not None
            assert p1_after_fail.next_retry_after > fail_time

            selectable = list(
                (
                    await session.execute(
                        build_selectable_pools_query(
                            now_utc=fail_time + timedelta(minutes=1),
                            statuses=("probation", "monitored"),
                            limit=50,
                        )
                    )
                )
                .scalars()
                .all()
            )
            selectable_ids = {p.id for p in selectable}
            assert p1.id not in selectable_ids
            assert p3.id in selectable_ids

            # Subsequent successful observation resets failure/backoff state.
            recover_time = fail_time + timedelta(minutes=20)
            await record_pool_observation_success(
                session,
                pool_id=p1.id,
                observed_at=recover_time,
                attempted_at=recover_time,
                base_price_usd=Decimal("1.30"),
                liquidity_usd=Decimal("55000"),
                volume_24h_usd=Decimal("30000"),
                buys_24h=50,
                sells_24h=40,
                policy=policy,
            )
            await session.commit()

            p1_recovered = (await session.execute(select(Pool).where(Pool.id == p1.id))).scalar_one()
            assert p1_recovered.consecutive_failures == 0
            assert p1_recovered.next_retry_after is None
            assert p1_recovered.last_failure_reason is None
            assert p1_recovered.last_observed_at == recover_time

    finally:
        async with session_factory() as session:
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_pool_addrs)))
            await session.execute(delete(Asset).where(Asset.mint_address.in_(test_mints)))
            await session.execute(
                delete(IngestionRun).where(IngestionRun.job_name == "pool_discovery")
            )
            await session.commit()
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_rediscovery_preserves_excluded_inactive_probation_and_backoff_state_pg() -> None:
    """Verify rediscovery cannot silently reset excluded/inactive/probation/eligible/backoff state."""
    db_settings = get_database_settings()
    engine = create_engine_from_url(db_settings.require_database_url())
    session_factory = create_session_factory(engine)

    test_pool_addrs = [TEST_POOL_1, TEST_POOL_2, TEST_POOL_3, TEST_POOL_4]
    test_mints = [TEST_MINT_A, TEST_MINT_B]

    class _FakeOnchainProvider:
        def __init__(self, items: list[dict]) -> None:
            self._items = items

        async def gt_discover_pools_paginated(
            self,
            *,
            network: str = "solana",
            endpoint_type: str = "trending_pools",
            query: str | None = None,
            max_pages: int = 2,
            max_results: int = 100,
            pacer=None,
        ):
            from backend.providers.onchain import (
                DiscoveryPageResult,
                DiscoveryResourceEntry,
                PaginatedPoolDiscoveryResult,
            )

            resp = OnchainResponse(data={"data": self._items})
            entries = tuple(
                DiscoveryResourceEntry(
                    pool_address=it["attributes"]["address"],
                    page=1,
                    resource=it,
                )
                for it in self._items
            )
            return PaginatedPoolDiscoveryResult(
                network=network,
                endpoint_type=endpoint_type,
                pages=(
                    DiscoveryPageResult(
                        page=1,
                        endpoint=f"GET /onchain/networks/{network}/{endpoint_type}",
                        request_params={"page": 1},
                        response=resp,
                        items_returned=len(self._items),
                    ),
                ),
                entries=entries,
                duplicates_skipped=0,
                truncated_by_max_results=False,
                truncated_by_max_pages=False,
            )

    try:
        async with session_factory() as session:
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_pool_addrs)))
            await session.execute(delete(Asset).where(Asset.mint_address.in_(test_mints)))
            await session.commit()

        now = datetime.now(timezone.utc)
        prob_start = now - timedelta(hours=5)
        prob_exp = now + timedelta(hours=43)
        low_act_since = now - timedelta(hours=100)
        future_obs = now + timedelta(minutes=30)
        future_retry = now + timedelta(minutes=45)

        async with session_factory() as session:
            dex = await upsert_dex(session, slug="raydium", name="Raydium")

            # 1. Excluded pool with explicit exclusion_reason.
            p_excl = await upsert_pool(
                session,
                pool_address=TEST_POOL_1,
                dex_id=dex.id,
                discovery_source="geckoterminal_new_pools",
                discovered_at=prob_start,
                monitoring_status="excluded",
                monitoring_tier=None,
            )
            p_excl.exclusion_reason = "unsupported_dex"

            # 2. Inactive pool with low_activity_since (rediscovered with sub-threshold liquidity).
            p_inact = await upsert_pool(
                session,
                pool_address=TEST_POOL_2,
                dex_id=dex.id,
                discovery_source="geckoterminal_trending_pools",
                discovered_at=prob_start,
                monitoring_status="inactive",
                monitoring_tier=None,
            )
            p_inact.low_activity_since = low_act_since

            # 3. Existing probation pool (must not reset probation_started_at / probation_expires_at).
            p_prob = await upsert_pool(
                session,
                pool_address=TEST_POOL_3,
                dex_id=dex.id,
                discovery_source="geckoterminal_new_pools",
                discovered_at=prob_start,
                monitoring_status="probation",
                monitoring_tier=3,
            )
            p_prob.probation_started_at = prob_start
            p_prob.probation_expires_at = prob_exp
            p_prob.probation_observation_count = 2
            p_prob.last_observed_at = now - timedelta(hours=1)

            # 4. Eligible pool with active failure/backoff and newer last_observed_at
            # (rediscovery with non-newer observation must NOT clear failure/backoff!).
            p_elig = await upsert_pool(
                session,
                pool_address=TEST_POOL_4,
                dex_id=dex.id,
                discovery_source="geckoterminal_trending_pools",
                discovered_at=prob_start,
                monitoring_status="eligible",
                monitoring_tier=2,
            )
            p_elig.last_observed_at = future_obs
            p_elig.consecutive_failures = 3
            p_elig.last_failure_at = future_obs
            p_elig.last_failure_reason = "HTTP 503"
            p_elig.next_retry_after = future_retry
            await session.commit()

        policy = PoolLifecyclePolicy(max_probation_pools=10, probation_min_observations=5)
        disc_cfg = PoolDiscoveryConfig(sources=("trending_pools",), max_pages=1, max_results=20)
        fake_onchain = _FakeOnchainProvider(
            [
                _make_pool_resource(TEST_POOL_1, base_mint=TEST_MINT_A, quote_mint=USDC_MINT),
                _make_pool_resource(
                    TEST_POOL_2,
                    base_mint=TEST_MINT_B,
                    quote_mint=USDC_MINT,
                    liquidity_usd="500",
                    volume_24h_usd="100",
                    buys_24h=1,
                    sells_24h=0,
                ),
                _make_pool_resource(TEST_POOL_3, base_mint=TEST_MINT_A, quote_mint=USDC_MINT),
                _make_pool_resource(TEST_POOL_4, base_mint=TEST_MINT_B, quote_mint=USDC_MINT),
            ]
        )
        watchlist = WatchlistConfig(schema_version=1, network="solana", assets=(), pools=())
        ctx = IngestionContext(
            session_factory=session_factory,
            watchlist=watchlist,
            onchain=fake_onchain,
            pool_discovery_config=disc_cfg,
            pool_lifecycle_policy=policy,
        )

        summary = await run_ingestion_job(
            ctx,
            job_name="pool_discovery",
            source="onchain",
            job_fn=run_pool_discovery_job,
        )
        assert summary.status == "success"

        async with session_factory() as session:
            r1 = (await session.execute(select(Pool).where(Pool.pool_address == TEST_POOL_1))).scalar_one()
            r2 = (await session.execute(select(Pool).where(Pool.pool_address == TEST_POOL_2))).scalar_one()
            r3 = (await session.execute(select(Pool).where(Pool.pool_address == TEST_POOL_3))).scalar_one()
            r4 = (await session.execute(select(Pool).where(Pool.pool_address == TEST_POOL_4))).scalar_one()

            # 1. Excluded pool and exclusion_reason preserved untouched.
            assert r1.monitoring_status == "excluded"
            assert r1.exclusion_reason == "unsupported_dex"

            # 2. Inactive pool with sub-threshold metrics stayed inactive (not reset to discovered).
            assert r2.monitoring_status == "inactive"
            assert r2.low_activity_since == low_act_since

            # 3. Probation window preserved (not reset) while observation count incremented by 1.
            assert r3.monitoring_status == "probation"
            assert r3.probation_started_at == prob_start
            assert r3.probation_expires_at == prob_exp
            assert r3.probation_observation_count == 3

            # 4. Eligible status and active failure/backoff preserved when discovery is not newer.
            assert r4.monitoring_status == "eligible"
            assert r4.monitoring_tier == 2
            assert r4.consecutive_failures == 3
            assert r4.next_retry_after == future_retry
            assert r4.last_failure_reason == "HTTP 503"

    finally:
        async with session_factory() as session:
            await session.execute(delete(Pool).where(Pool.pool_address.in_(test_pool_addrs)))
            await session.execute(delete(Asset).where(Asset.mint_address.in_(test_mints)))
            await session.execute(
                delete(IngestionRun).where(IngestionRun.job_name == "pool_discovery")
            )
            await session.commit()
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_migration_0009_backfill_classification_pg() -> None:
    """Verify migration 0009 classifies known V1 watchlist vs. non-watchlist legacy rows accurately."""
    db_settings = get_database_settings()
    engine = create_engine_from_url(db_settings.require_database_url())
    session_factory = create_session_factory(engine)
    alembic_bin = str(Path(sys.executable).parent / "alembic")

    v1_pool_addr = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
    legacy_non_wl_mint = TEST_MINT_B
    legacy_non_wl_pool = TEST_POOL_4

    try:
        # 1. Downgrade to 0008 so we can seed pre-0009 rows (both watchlist and non-watchlist).
        down = subprocess.run(
            [alembic_bin, "-c", "database/alembic.ini", "downgrade", "0008_automated_report_triggers"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert down.returncode == 0, down.stderr

        # Ensure known V1 watchlist rows + non-watchlist legacy rows exist under 0008 schema.
        async with session_factory() as session:
            await session.execute(
                text(
                    "INSERT INTO assets (mint_address, symbol, name, is_active) "
                    "VALUES (:m1, 'SOL', 'Wrapped SOL', true), (:m2, 'USDC', 'USD Coin', true), "
                    "(:m3, 'BONK', 'Legacy Non-Watchlist Token', true) "
                    "ON CONFLICT (mint_address) DO NOTHING"
                ),
                {"m1": SOL_MINT, "m2": USDC_MINT, "m3": legacy_non_wl_mint},
            )
            await session.execute(
                text(
                    "INSERT INTO pools (pool_address, network, name) "
                    "VALUES (:p1, 'solana', 'SOL / USDC'), (:p2, 'solana', 'Legacy Non-Watchlist Pool') "
                    "ON CONFLICT (pool_address) DO NOTHING"
                ),
                {"p1": v1_pool_addr, "p2": legacy_non_wl_pool},
            )
            await session.commit()

        # 2. Upgrade to 0009 and verify exact classification.
        up = subprocess.run(
            [alembic_bin, "-c", "database/alembic.ini", "upgrade", "head"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert up.returncode == 0, up.stderr

        async with session_factory() as session:
            sol = (await session.execute(select(Asset).where(Asset.mint_address == SOL_MINT))).scalar_one()
            usdc = (await session.execute(select(Asset).where(Asset.mint_address == USDC_MINT))).scalar_one()
            non_wl_asset = (
                await session.execute(select(Asset).where(Asset.mint_address == legacy_non_wl_mint))
            ).scalar_one()

            wl_pool = (await session.execute(select(Pool).where(Pool.pool_address == v1_pool_addr))).scalar_one()
            non_wl_pool = (
                await session.execute(select(Pool).where(Pool.pool_address == legacy_non_wl_pool))
            ).scalar_one()

            # Known V1 watchlist assets: is_watchlist=True, discovery_source='watchlist_seed'.
            assert sol.is_watchlist is True
            assert sol.discovery_source == "watchlist_seed"
            assert sol.discovered_at is not None
            assert usdc.is_watchlist is True
            assert usdc.discovery_source == "watchlist_seed"

            # Non-watchlist legacy asset: is_watchlist=False, discovery_source='legacy_v1'.
            assert non_wl_asset.is_watchlist is False
            assert non_wl_asset.discovery_source == "legacy_v1"
            assert non_wl_asset.discovered_at is not None

            # Existing V1 pools: safe monitored Tier 1 defaults + accurate provenance.
            assert wl_pool.discovery_source == "watchlist_seed"
            assert wl_pool.monitoring_status == "monitored"
            assert wl_pool.monitoring_tier == 1
            assert non_wl_pool.discovery_source == "legacy_v1"
            assert non_wl_pool.monitoring_status == "monitored"
            assert non_wl_pool.monitoring_tier == 1

    finally:
        # Always leave DB at head and remove synthetic non-watchlist test rows.
        subprocess.run(
            [alembic_bin, "-c", "database/alembic.ini", "upgrade", "head"],
            capture_output=True,
            text=True,
            check=False,
        )
        async with session_factory() as session:
            await session.execute(delete(Pool).where(Pool.pool_address == legacy_non_wl_pool))
            await session.execute(delete(Asset).where(Asset.mint_address == legacy_non_wl_mint))
            await session.commit()
        await engine.dispose()
