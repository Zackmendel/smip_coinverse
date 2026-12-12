from contextlib import asynccontextmanager
from decimal import Decimal
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import uuid
import pytest
from sqlalchemy import func, select, text

from backend.config import get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url, create_session_factory
from backend.ingestion.context import IngestionContext
from backend.ingestion.jobs import (
    ALL_JOBS_ORDER,
    JOB_REGISTRY,
    run_holders_job,
    run_market_job,
    run_news_job,
    run_pool_details_job,
    run_pools_job,
    run_supply_job,
)
from backend.ingestion.rate_limit import ProviderPacer
from backend.ingestion.runner import (
    JobExecutionSummary,
    run_ingestion_job,
    sanitize_request_params,
    sanitize_text,
)
from backend.ingestion.watchlist import load_watchlist
from backend.models.onchain import NewsItem, OhlcvCandle, PoolTrade, TokenHolderSnapshot
from backend.models.provenance import IngestionRun, RawApiResponse
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.providers.coingecko import CoinMarket, GenericCoinGeckoResponse, SimplePriceResponse
from backend.providers.http import parse_json_decimal
from backend.providers.onchain import OnchainResponse, PoolDetailsBundle
from backend.providers.solana_rpc import SolanaRPCResponse
from backend.ingestion.monitoring import (
    EndpointUsageRow,
    OperationalStatusReport,
    RunHealthRow,
    TableFreshnessRow,
    format_operational_report,
)
from backend.scripts.ingest import (
    build_parser,
    execute_jobs,
    format_summary_lines,
    resolve_job_names,
    validate_cycle_args,
)

FIXTURES_DIR = Path("data/fixtures")


# ---------------------------------------------------------------------------
# Offline mocked helpers
# ---------------------------------------------------------------------------


class _FakeSession:
    def __init__(self) -> None:
        self.committed = 0

    async def commit(self) -> None:
        self.committed += 1


def _make_fake_session_factory():
    @asynccontextmanager
    async def _factory():
        yield _FakeSession()

    return _factory


def _fast_pacers() -> dict[str, ProviderPacer]:
    return {
        "coingecko": ProviderPacer(max_concurrency=2, min_interval_seconds=0.0),
        "onchain": ProviderPacer(max_concurrency=2, min_interval_seconds=0.0),
        "onchain_pool_details": ProviderPacer(max_concurrency=1, min_interval_seconds=0.0),
        "solana_rpc": ProviderPacer(max_concurrency=2, min_interval_seconds=0.0),
    }


class _MockCoinGeckoProvider:
    def __init__(self, *, news_override: Any = None) -> None:
        self._news_override = news_override

    async def get_coin_markets(self, vs_currency: str = "usd", ids: str = "solana") -> list[CoinMarket]:
        return [
            CoinMarket.model_validate(
                {
                    "id": "solana",
                    "symbol": "sol",
                    "name": "Solana",
                    "current_price": Decimal("61.81"),
                    "market_cap": Decimal("36709079960"),
                    "total_volume": Decimal("2930634545"),
                    "fully_diluted_valuation": Decimal("39496040612"),
                    "price_change_percentage_24h": Decimal("3.23069"),
                    "last_updated": "2026-12-09T12:49:44.000Z",
                }
            )
        ]

    async def get_simple_token_price(
        self, platform_id: str = "solana", contract_addresses: str = "", vs_currencies: str = "usd"
    ) -> SimplePriceResponse:
        fixture = parse_json_decimal((FIXTURES_DIR / "coingecko_simple_token_price_solana.json").read_text())
        return SimplePriceResponse(prices=fixture["prices"])

    async def get_news(self, page: int = 1) -> GenericCoinGeckoResponse:
        if self._news_override is not None:
            return GenericCoinGeckoResponse(data=self._news_override)
        fixture = json.loads((FIXTURES_DIR / "coingecko_news.json").read_text())
        return GenericCoinGeckoResponse(data=fixture["data"][:3])


class _MockOnchainProvider:
    async def gt_get_multi_pools(self, network: str = "solana", pool_addresses: list[str] | None = None) -> OnchainResponse:
        fixture = parse_json_decimal((FIXTURES_DIR / "onchain_multi_pools.json").read_text())
        return OnchainResponse(data=fixture["data"])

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

        fixture = parse_json_decimal((FIXTURES_DIR / "onchain_multi_pools.json").read_text())
        raw_items = fixture["data"]["data"]
        resp = OnchainResponse(data=fixture["data"])
        entries = tuple(
            DiscoveryResourceEntry(
                pool_address=item["attributes"]["address"],
                page=1,
                resource=item,
            )
            for item in raw_items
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
                    items_returned=len(raw_items),
                ),
            ),
            entries=entries,
            duplicates_skipped=0,
            truncated_by_max_results=False,
            truncated_by_max_pages=False,
        )

    async def gt_get_pool_details(
        self,
        network: str = "solana",
        pool_address: str = "",
        timeframe: str = "hour",
        aggregate: int = 1,
        limit: int = 100,
        currency: str = "usd",
        token: str = "base",
    ) -> PoolDetailsBundle:
        fixture = parse_json_decimal((FIXTURES_DIR / "onchain_pool_details_and_trades.json").read_text())
        # Trim OHLCV and trades to 3 rows for fast test execution
        trimmed_ohlcv = {
            "data": {
                "id": fixture["ohlcv"]["data"]["data"]["id"],
                "type": "ohlcv_request_response",
                "attributes": {
                    "ohlcv_list": fixture["ohlcv"]["data"]["data"]["attributes"]["ohlcv_list"][:3],
                },
            }
        }
        trimmed_trades = {"data": fixture["trades"]["data"]["data"][:3]}
        return PoolDetailsBundle(
            pool_info=OnchainResponse(data=fixture["pool_info"]["data"]),
            ohlcv=OnchainResponse(data=trimmed_ohlcv),
            trades=OnchainResponse(data=trimmed_trades),
        )

    async def gt_get_token_top_holders(self, network: str = "solana", token_address: str = "") -> OnchainResponse:
        fixture = parse_json_decimal((FIXTURES_DIR / "onchain_top_holders.json").read_text())
        return OnchainResponse(data=fixture["data"])


class _MockSolanaProvider:
    def __init__(self, *, fail_mint: str | None = None) -> None:
        self._fail_mint = fail_mint

    async def sol_get_token_supply(self, mint_pubkey: str) -> SolanaRPCResponse:
        if self._fail_mint and mint_pubkey == self._fail_mint:
            raise RuntimeError("HTTP 503 for https://rpc.example.com/?api-key=SUPER_SECRET_KEY")
        fixture = parse_json_decimal((FIXTURES_DIR / "solana_get_token_supply.json").read_text())
        return SolanaRPCResponse.model_validate(fixture)


# ---------------------------------------------------------------------------
# Offline unit tests (no PostgreSQL required)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_runner_lifecycle_success_partial_and_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, Any]] = []

    async def fake_start(session, *, job_name, source):
        run_id = uuid.uuid4()
        events.append(("start", (job_name, source, run_id)))
        return SimpleNamespace(id=run_id)

    async def fake_finish(session, run_id, *, status, records_written=0, error_message=None):
        events.append(("finish", (run_id, status, records_written, error_message)))

    monkeypatch.setattr("backend.ingestion.runner.start_ingestion_run", fake_start)
    monkeypatch.setattr("backend.ingestion.runner.finish_ingestion_run", fake_finish)

    ctx = IngestionContext(session_factory=_make_fake_session_factory(), watchlist=load_watchlist(), pacers=_fast_pacers())

    # 1. Success
    async def ok_job(_ctx, handle):
        handle.records_written = 4

    s_ok = await run_ingestion_job(ctx, job_name="ok", source="test", job_fn=ok_job)
    assert s_ok.status == "success"
    assert s_ok.records_written == 4
    assert events[-1][1][1] == "success"

    # 2. Partial (wrote some records + recorded an error)
    async def partial_job(_ctx, handle):
        handle.records_written = 2
        handle.record_error("one target failed")

    s_partial = await run_ingestion_job(ctx, job_name="part", source="test", job_fn=partial_job)
    assert s_partial.status == "partial"
    assert s_partial.records_written == 2
    assert events[-1][1][1] == "partial"

    # 3. Failed (unhandled exception, zero records written -> never stuck in 'running')
    async def boom_job(_ctx, handle):
        raise RuntimeError("boom at https://rpc.example.com/?api-key=SECRET123")

    s_fail = await run_ingestion_job(ctx, job_name="boom", source="test", job_fn=boom_job)
    assert s_fail.status == "failed"
    assert s_fail.records_written == 0
    assert events[-1][1][1] == "failed"
    assert "SECRET123" not in (events[-1][1][3] or "")


@pytest.mark.asyncio
async def test_raw_response_persisted_before_normalized_records_and_id_propagated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    call_order: list[str] = []
    captured_raw_ids: list[int | None] = []

    async def fake_start(session, *, job_name, source):
        return SimpleNamespace(id=uuid.uuid4())

    async def fake_finish(session, run_id, *, status, records_written=0, error_message=None):
        pass

    async def fake_record_raw(session, **kwargs):
        call_order.append("raw")
        return SimpleNamespace(id=777)

    async def fake_upsert_news(session, rows):
        call_order.append("normalized")
        captured_raw_ids.extend(r["raw_api_response_id"] for r in rows)
        return len(rows)

    monkeypatch.setattr("backend.ingestion.runner.start_ingestion_run", fake_start)
    monkeypatch.setattr("backend.ingestion.runner.finish_ingestion_run", fake_finish)
    monkeypatch.setattr("backend.ingestion.runner.record_raw_api_response", fake_record_raw)
    monkeypatch.setattr("backend.ingestion.jobs.news.upsert_news_items", fake_upsert_news)

    ctx = IngestionContext(
        session_factory=_make_fake_session_factory(),
        watchlist=load_watchlist(),
        coingecko=_MockCoinGeckoProvider(),
        pacers=_fast_pacers(),
    )
    summary = await run_ingestion_job(ctx, job_name="news", source="coingecko", job_fn=run_news_job)

    assert summary.status == "success"
    assert summary.records_written == 3
    assert summary.requests_made == 1
    assert call_order == ["raw", "normalized"]
    assert captured_raw_ids == [777, 777, 777]


@pytest.mark.asyncio
async def test_failure_after_raw_response_preserves_raw_and_marks_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_persisted: list[int] = []
    finished_statuses: list[tuple[str, str | None]] = []

    async def fake_start(session, *, job_name, source):
        return SimpleNamespace(id=uuid.uuid4())

    async def fake_finish(session, run_id, *, status, records_written=0, error_message=None):
        finished_statuses.append((status, error_message))

    async def fake_record_raw(session, **kwargs):
        raw_persisted.append(901)
        return SimpleNamespace(id=901)

    monkeypatch.setattr("backend.ingestion.runner.start_ingestion_run", fake_start)
    monkeypatch.setattr("backend.ingestion.runner.finish_ingestion_run", fake_finish)
    monkeypatch.setattr("backend.ingestion.runner.record_raw_api_response", fake_record_raw)

    # Bad URL triggers NormalizationError AFTER raw_api_responses is persisted
    bad_news = [{"url": "ftp://invalid.example.com", "title": "Invalid Scheme"}]
    ctx = IngestionContext(
        session_factory=_make_fake_session_factory(),
        watchlist=load_watchlist(),
        coingecko=_MockCoinGeckoProvider(news_override=bad_news),
        pacers=_fast_pacers(),
    )
    summary = await run_ingestion_job(ctx, job_name="news", source="coingecko", job_fn=run_news_job)

    assert raw_persisted == [901]
    assert summary.status == "failed"
    assert summary.records_written == 0
    assert finished_statuses[0][0] == "failed"
    assert "NormalizationError" in (finished_statuses[0][1] or "")


@pytest.mark.asyncio
async def test_partial_supply_job_failure_masks_secret_url(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_start(session, *, job_name, source):
        return SimpleNamespace(id=uuid.uuid4())

    async def fake_finish(session, run_id, *, status, records_written=0, error_message=None):
        pass

    async def fake_record_raw(session, **kwargs):
        return SimpleNamespace(id=101)

    async def fake_ensure_registry(session, ctx):
        return {}, {}, {}

    async def fake_upsert_asset(session, **kwargs):
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr("backend.ingestion.runner.start_ingestion_run", fake_start)
    monkeypatch.setattr("backend.ingestion.runner.finish_ingestion_run", fake_finish)
    monkeypatch.setattr("backend.ingestion.runner.record_raw_api_response", fake_record_raw)
    monkeypatch.setattr("backend.ingestion.jobs.supply.ensure_watchlist_registry", fake_ensure_registry)
    monkeypatch.setattr("backend.ingestion.jobs.supply.upsert_asset", fake_upsert_asset)

    wl = load_watchlist()
    usdc_mint = wl.assets[1].mint_address
    ctx = IngestionContext(
        session_factory=_make_fake_session_factory(),
        watchlist=wl,
        solana=_MockSolanaProvider(fail_mint=usdc_mint),
        pacers=_fast_pacers(),
    )
    summary = await run_ingestion_job(ctx, job_name="supply", source="solana_rpc", job_fn=run_supply_job)

    assert summary.status == "partial"
    assert summary.records_written == 1
    assert summary.requests_made == 2
    assert len(summary.errors) == 1
    assert "SUPER_SECRET_KEY" not in summary.errors[0]
    assert "https://rpc.example.com/?***" in summary.errors[0]


def test_secret_masking_and_cli_validation() -> None:
    assert "MY_SECRET" not in sanitize_text("failed at https://user:pass@rpc.example.com/v1?api-key=MY_SECRET")
    params = sanitize_request_params({"ids": "solana", "x-cg-pro-api-key": "SECRET_KEY", "api_key": "SECRET2"})
    assert params == {"ids": "solana", "x-cg-pro-api-key": "***", "api_key": "***"}

    parser = build_parser()
    parsed = parser.parse_args(["--job", "all"])
    assert parsed.job == "all"
    assert resolve_job_names("all") == list(ALL_JOBS_ORDER)
    assert resolve_job_names("pools") == ["pools"]

    with pytest.raises(SystemExit):
        parser.parse_args(["--job", "nonexistent"])

    lines = format_summary_lines(
        [
            JobExecutionSummary(
                job_name="pools",
                source="onchain",
                run_id=uuid.uuid4(),
                status="success",
                records_written=1,
                requests_made=1,
            )
        ]
    )
    assert any("job=pools" in line and "status=success" in line for line in lines)

    # Bounded cycle safety guards
    validate_cycle_args(1, 0)
    validate_cycle_args(2, 60)
    with pytest.raises(ValueError, match="between 1 and 10"):
        validate_cycle_args(11, 60)
    with pytest.raises(ValueError, match=">= 60"):
        validate_cycle_args(2, 10)

    # Operational report formatting
    from datetime import datetime, timezone

    rep = OperationalStatusReport(
        checked_at=datetime(2026, 12, 9, 13, 45, 0, tzinfo=timezone.utc),
        freshness=(
            TableFreshnessRow("pool_snapshots", 3, 3, None, None, 1.2, False),
        ),
        endpoint_usage=(
            EndpointUsageRow("onchain", "GET /onchain/networks/solana/pools/multi/{addresses}", 2, 3, 3),
        ),
        run_health=(
            RunHealthRow("pools", 3, 3, 0, 0, 0, None),
        ),
        total_raw_responses=23,
        unlinked_normalized_rows=0,
    )
    rep_lines = format_operational_report(rep)
    assert any("pool_snapshots: rows=3 linked=3" in line and "[FRESH]" in line for line in rep_lines)


# ---------------------------------------------------------------------------
# PostgreSQL integration tests (mocked providers against live local Postgres)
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
async def test_pg_jobs_end_to_end_idempotent_reruns_and_raw_traceability() -> None:
    """Run all Step 2.3 jobs twice with mocked providers against live PostgreSQL (`smip_app`)."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    wl = load_watchlist()

    ctx = IngestionContext(
        session_factory=session_factory,
        watchlist=wl,
        coingecko=_MockCoinGeckoProvider(),
        onchain=_MockOnchainProvider(),
        solana=_MockSolanaProvider(),
        pacers=_fast_pacers(),
    )

    all_job_names = list(JOB_REGISTRY.keys())
    try:
        # Run 1
        summaries_1 = await execute_jobs(ctx, all_job_names)
        assert all(s.status == "success" for s in summaries_1), summaries_1

        # Run 2 (idempotent rerun)
        summaries_2 = await execute_jobs(ctx, all_job_names)
        assert all(s.status == "success" for s in summaries_2), summaries_2

        # Verify raw_api_responses and normalized tables have valid FK links
        async with session_factory() as session:
            for model_cls in (
                TokenMarketSnapshot,
                PoolSnapshot,
                OhlcvCandle,
                PoolTrade,
                TokenHolderSnapshot,
                NewsItem,
            ):
                count = await session.scalar(select(func.count()).select_from(model_cls))
                assert count is not None and count >= 1, f"{model_cls.__tablename__} expected rows"
                null_raw = await session.scalar(
                    select(func.count()).select_from(model_cls).where(model_cls.raw_api_response_id.is_(None))
                )
                assert null_raw == 0, f"{model_cls.__tablename__} had rows missing raw_api_response_id"

            # Verify raw_api_responses is append-only across both runs
            run_ids = [s.run_id for s in summaries_1 + summaries_2]
            raw_count = await session.scalar(
                select(func.count()).select_from(RawApiResponse).where(RawApiResponse.ingestion_run_id.in_(run_ids))
            )
            assert raw_count is not None and raw_count >= 14  # >= 7 raw calls per full pass

            # Verify holder classification preserved in DB (provider_unclassified, is_lp_or_program=None)
            lp_holder = (
                await session.execute(
                    select(TokenHolderSnapshot).where(TokenHolderSnapshot.label == "LP").limit(1)
                )
            ).scalar_one()
            assert lp_holder.subject_type == "provider_unclassified"
            assert lp_holder.owner_address is None
            assert lp_holder.is_lp_or_program is None

        # Verify post-raw-persistence failure preserves raw row in Postgres
        bad_ctx = IngestionContext(
            session_factory=session_factory,
            watchlist=wl,
            coingecko=_MockCoinGeckoProvider(news_override=[{"url": "ftp://bad.test", "title": "Bad"}]),
            pacers=_fast_pacers(),
        )
        fail_summary = await run_ingestion_job(bad_ctx, job_name="news", source="coingecko", job_fn=run_news_job)
        assert fail_summary.status == "failed"

        async with session_factory() as session:
            failed_run = await session.scalar(select(IngestionRun).where(IngestionRun.id == fail_summary.run_id))
            assert failed_run is not None
            assert failed_run.status == "failed"
            assert failed_run.error_message is not None
            preserved_raw = await session.scalar(
                select(func.count()).select_from(RawApiResponse).where(RawApiResponse.ingestion_run_id == fail_summary.run_id)
            )
            assert preserved_raw == 1

        # Clean up test data created by this integration test
        all_run_ids = [s.run_id for s in summaries_1 + summaries_2] + [fail_summary.run_id]
        async with session_factory() as session:
            for tbl in (
                "token_market_snapshots",
                "pool_snapshots",
                "ohlcv_candles",
                "pool_trades",
                "token_holder_snapshots",
                "news_items",
                "raw_api_responses",
            ):
                await session.execute(
                    text(f"DELETE FROM {tbl} WHERE ingestion_run_id = ANY(:ids)"),
                    {"ids": all_run_ids},
                )
            await session.execute(
                text("DELETE FROM ingestion_runs WHERE id = ANY(:ids)"),
                {"ids": all_run_ids},
            )
            await session.commit()
    finally:
        await engine.dispose()
