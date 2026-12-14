from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import uuid
import pytest
from sqlalchemy import Numeric, delete, func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

import backend.models  # noqa: F401
from backend.config import DatabaseSettings, get_database_settings
from backend.db.base import Base
from backend.db.health import check_database_health
from backend.db.precision import (
    round_derived_pct,
    round_derived_price,
    round_derived_ratio,
    round_derived_usd,
)
from backend.db.session import create_engine_from_url, create_session_factory
from backend.models.intelligence import AiReport, ReportApproval, ReportEvidence, ReportPublication
from backend.models.onchain import NewsItem, OhlcvCandle, PoolTrade, TokenHolderSnapshot
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.providers.http import parse_json_decimal
from backend.repositories import (
    attach_report_evidence,
    finish_ingestion_run,
    link_token_pool,
    record_raw_api_response,
    start_ingestion_run,
    upsert_asset,
    upsert_dex,
    upsert_news_items,
    upsert_ohlcv_candles,
    upsert_pool,
    upsert_pool_snapshot,
    upsert_pool_trades,
    upsert_token_holder_snapshots,
    upsert_token_market_snapshot,
    validate_evidence_reference,
)

FIXTURES_DIR = Path("data/fixtures")


# ---------------------------------------------------------------------------
# Offline unit tests (no live database required)
# ---------------------------------------------------------------------------


def test_database_settings_require_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_MIGRATION_URL", raising=False)
    settings = DatabaseSettings(_env_file=None)
    with pytest.raises(ValueError, match="DATABASE_URL"):
        settings.require_database_url()
    with pytest.raises(ValueError, match="DATABASE_MIGRATION_URL"):
        settings.require_migration_url()


def test_precision_rounding_helpers_use_round_half_even() -> None:
    assert round_derived_usd(Decimal("12.345")) == Decimal("12.34")
    assert round_derived_usd(Decimal("12.355")) == Decimal("12.36")
    assert round_derived_price(Decimal("0.000000015")) == Decimal("0.00000002")
    assert round_derived_pct(Decimal("30.3426555")) == Decimal("30.342656")
    assert round_derived_ratio(Decimal("1.234567895")) == Decimal("1.23456790")


def test_all_17_tables_registered_on_metadata() -> None:
    expected = {
        "assets",
        "dexes",
        "pools",
        "token_pools",
        "ingestion_runs",
        "raw_api_responses",
        "token_market_snapshots",
        "pool_snapshots",
        "ohlcv_candles",
        "pool_trades",
        "token_holder_snapshots",
        "news_items",
        "intelligence_events",
        "ai_reports",
        "report_evidence",
        "report_approvals",
        "report_publications",
        "report_relations",
        "pipeline_runs",
        "report_trigger_claims",
        "admin_auth_challenges",
        "admin_auth_sessions",
        "market_sentiment_snapshots",
        "onchain_activity_snapshots",
        "users",
        "user_watchlists",
        "user_alert_rules",
        "user_alert_deliveries",
        "user_alert_acknowledgements",
        "user_research_requests",
    }
    assert set(Base.metadata.tables.keys()) == expected


def test_raw_api_response_fk_defined_on_all_6_observation_tables() -> None:
    target_tables = (
        "token_market_snapshots",
        "pool_snapshots",
        "ohlcv_candles",
        "pool_trades",
        "token_holder_snapshots",
        "news_items",
    )
    for table_name in target_tables:
        table = Base.metadata.tables[table_name]
        assert "raw_api_response_id" in table.c
        col = table.c["raw_api_response_id"]
        assert col.nullable is True
        fks = list(col.foreign_keys)
        assert len(fks) == 1
        assert fks[0].target_fullname == "raw_api_responses.id"
        assert fks[0].ondelete == "SET NULL"


def test_raw_numeric_columns_are_unconstrained() -> None:
    """Ensure raw financial/token NUMERIC columns have no silent precision/scale truncation."""
    checked = [
        ("assets", "total_supply"),
        ("token_market_snapshots", "aggregated_price_usd"),
        ("token_market_snapshots", "aggregated_volume_24h_usd"),
        ("pool_snapshots", "pool_base_price_usd"),
        ("pool_snapshots", "pool_liquidity_usd"),
        ("ohlcv_candles", "open"),
        ("pool_trades", "pool_volume_usd"),
        ("token_holder_snapshots", "amount"),
        ("token_holder_snapshots", "pct_supply"),
    ]
    for table_name, col_name in checked:
        col = Base.metadata.tables[table_name].c[col_name]
        assert isinstance(col.type, Numeric)
        assert col.type.precision is None
        assert col.type.scale is None


@pytest.mark.asyncio
async def test_health_check_returns_generic_error_on_failure() -> None:
    class _BrokenEngine:
        def connect(self):
            raise RuntimeError("sensitive internal connection string: secret_password")

    result = await check_database_health(_BrokenEngine())  # type: ignore[arg-type]
    assert result.ok is False
    assert result.detail == "database unavailable"
    assert "secret_password" not in result.detail


# ---------------------------------------------------------------------------
# PostgreSQL integration tests (run against live local Postgres via smip_app)
# ---------------------------------------------------------------------------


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
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip("Local PostgreSQL is not reachable")
    return engine


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_health_check_succeeds_with_app_role() -> None:
    engine = await _require_live_engine()
    try:
        result = await check_database_health(engine)
        assert result.ok is True
        assert result.detail == "connected"
        assert result.latency_ms >= 0.0
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_least_privilege_app_role_cannot_run_ddl() -> None:
    engine = await _require_live_engine()
    try:
        async with engine.connect() as conn:
            current_user = (await conn.execute(text("SELECT current_user"))).scalar_one()
            assert current_user == "smip_app"

        # DDL operations must be denied for smip_app
        for forbidden_sql in (
            "DROP TABLE assets",
            "CREATE TABLE forbidden_ddl_test (id INT)",
            "TRUNCATE TABLE assets",
        ):
            async with engine.connect() as conn:
                with pytest.raises(ProgrammingError):
                    await conn.execute(text(forbidden_sql))
                await conn.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_idempotent_ingestion_and_precision_with_fixtures() -> None:
    """Ingest real fixture payloads twice and verify zero duplicates and exact Decimal preservation."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    observed_at = datetime(2026, 12, 8, 17, 20, 0, tzinfo=timezone.utc)

    price_fixture = parse_json_decimal((FIXTURES_DIR / "coingecko_simple_token_price_solana.json").read_text())
    pool_bundle = parse_json_decimal((FIXTURES_DIR / "onchain_pool_details_and_trades.json").read_text())
    holders_fixture = parse_json_decimal((FIXTURES_DIR / "onchain_top_holders.json").read_text())
    news_fixture = json.loads((FIXTURES_DIR / "coingecko_news.json").read_text())

    sol_mint = "So11111111111111111111111111111111111111112"
    usdc_mint = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
    pool_attrs = pool_bundle["pool_info"]["data"]["data"]["attributes"]
    pool_rels = pool_bundle["pool_info"]["data"]["data"]["relationships"]
    pool_address = pool_attrs["address"]
    dex_slug = pool_rels["dex"]["data"]["id"]

    # High-precision trade volume with 36 decimal digits from real fixture
    sample_trades = pool_bundle["trades"]["data"]["data"][:3]
    expected_exact_trade_vol = Decimal(sample_trades[0]["attributes"]["volume_in_usd"])
    sample_candles = pool_bundle["ohlcv"]["data"]["data"]["attributes"]["ohlcv_list"][:3]
    sample_holders = holders_fixture["data"]["data"]["attributes"]["holders"][:3]
    sample_news = news_fixture["data"][:3]

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            async with session_factory(bind=conn) as session:
                async def run_ingest_once() -> tuple[uuid.UUID, uuid.UUID, int]:
                    run = await start_ingestion_run(session, job_name="fixture_smoke_ingest", source="coingecko")
                    await record_raw_api_response(
                        session,
                        ingestion_run_id=run.id,
                        source="coingecko",
                        endpoint="GET /simple/token_price/solana",
                        payload=json.loads((FIXTURES_DIR / "coingecko_simple_token_price_solana.json").read_text()),
                        http_status=200,
                    )

                    sol = await upsert_asset(
                        session, mint_address=sol_mint, coingecko_id="solana", symbol="SOL", name="Solana", decimals=9
                    )
                    usdc = await upsert_asset(
                        session, mint_address=usdc_mint, coingecko_id="usd-coin", symbol="USDC", name="USD Coin", decimals=6
                    )
                    dex = await upsert_dex(session, slug=dex_slug, name="Raydium")
                    pool = await upsert_pool(
                        session,
                        pool_address=pool_address,
                        dex_id=dex.id,
                        name=pool_attrs["name"],
                    )
                    await link_token_pool(session, asset_id=sol.id, pool_id=pool.id, token_position=0)
                    await link_token_pool(session, asset_id=usdc.id, pool_id=pool.id, token_position=1)

                    market_snap = await upsert_token_market_snapshot(
                        session,
                        asset_id=usdc.id,
                        ingestion_run_id=run.id,
                        source="coingecko",
                        observed_at=observed_at,
                        aggregated_price_usd=Decimal(price_fixture["prices"][usdc_mint]["usd"]),
                    )

                    await upsert_pool_snapshot(
                        session,
                        pool_id=pool.id,
                        ingestion_run_id=run.id,
                        source="onchain",
                        observed_at=observed_at,
                        pool_base_price_usd=Decimal(pool_attrs["base_token_price_usd"]),
                        pool_quote_price_usd=Decimal(pool_attrs["quote_token_price_usd"]),
                        pool_liquidity_usd=Decimal(pool_attrs["reserve_in_usd"]),
                        pool_volume_24h_usd=Decimal(pool_attrs["volume_usd"]["h24"]),
                        pool_volume_1h_usd=Decimal(pool_attrs["volume_usd"]["h1"]),
                        buys_24h=int(pool_attrs["transactions"]["h24"]["buys"]),
                        sells_24h=int(pool_attrs["transactions"]["h24"]["sells"]),
                        unique_traders_24h=int(pool_attrs["transactions"]["h24"]["unique_traders"]),
                    )

                    await upsert_ohlcv_candles(
                        session,
                        [
                            {
                                "pool_id": pool.id,
                                "ingestion_run_id": run.id,
                                "timeframe": "hour",
                                "open_time": datetime.fromtimestamp(int(c[0]), tz=timezone.utc),
                                "open": Decimal(str(c[1])),
                                "high": Decimal(str(c[2])),
                                "low": Decimal(str(c[3])),
                                "close": Decimal(str(c[4])),
                                "pool_volume_usd": Decimal(str(c[5])),
                                "source": "onchain",
                            }
                            for c in sample_candles
                        ],
                    )

                    await upsert_pool_trades(
                        session,
                        [
                            {
                                "pool_id": pool.id,
                                "ingestion_run_id": run.id,
                                "external_trade_id": t["id"],
                                "tx_hash": t["attributes"]["tx_hash"],
                                "block_number": int(t["attributes"]["block_number"]),
                                "tx_from_address": t["attributes"]["tx_from_address"],
                                "kind": t["attributes"]["kind"],
                                "from_token_address": t["attributes"]["from_token_address"],
                                "to_token_address": t["attributes"]["to_token_address"],
                                "from_token_amount": Decimal(str(t["attributes"]["from_token_amount"])),
                                "to_token_amount": Decimal(str(t["attributes"]["to_token_amount"])),
                                "price_from_usd": Decimal(str(t["attributes"]["price_from_in_usd"])),
                                "price_to_usd": Decimal(str(t["attributes"]["price_to_in_usd"])),
                                "pool_volume_usd": Decimal(str(t["attributes"]["volume_in_usd"])),
                                "is_anomalous": bool(t["attributes"]["is_anomalous"]),
                                "traded_at": datetime.fromisoformat(
                                    t["attributes"]["block_timestamp"].replace("Z", "+00:00")
                                ),
                                "source": "onchain",
                            }
                            for t in sample_trades
                        ],
                    )

                    await upsert_token_holder_snapshots(
                        session,
                        [
                            {
                                "asset_id": sol.id,
                                "ingestion_run_id": run.id,
                                "subject_type": "provider_unclassified",
                                "subject_address": h["address"],
                                "token_account_address": None,
                                "owner_address": None,
                                "rank": int(h["rank"]),
                                "label": h["label"],
                                "is_lp_or_program": h["label"] == "LP",
                                "amount": Decimal(str(h["amount"])),
                                "pct_supply": Decimal(str(h["percentage"])),
                                "value_usd": Decimal(str(h["value"])),
                                "source": "onchain",
                                "observed_at": observed_at,
                            }
                            for h in sample_holders
                        ],
                    )

                    await upsert_news_items(
                        session,
                        [
                            {
                                "ingestion_run_id": run.id,
                                "url": n["url"],
                                "title": n["title"],
                                "source_name": n["source_name"],
                                "author": n["author"],
                                "image_url": n["image"],
                                "item_type": n["type"],
                                "related_coin_ids": n["related_coin_ids"],
                                "published_at": datetime.fromisoformat(
                                    n["posted_at"].replace("Z", "+00:00")
                                ),
                                "source": "coingecko",
                            }
                            for n in sample_news
                        ],
                    )

                    await finish_ingestion_run(session, run.id, status="success", records_written=10)
                    return sol.id, pool.id, market_snap.id, run.id

                # Run 1
                sol_id_1, pool_id_1, snap_id_1, _run_id_1 = await run_ingest_once()
                # Run 2 (idempotent replay)
                sol_id_2, pool_id_2, snap_id_2, run_id_2 = await run_ingest_once()

                assert sol_id_1 == sol_id_2
                assert pool_id_1 == pool_id_2
                assert snap_id_1 == snap_id_2

                # Assert exact deduplicated counts for this test's ingestion run
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(TokenMarketSnapshot)
                        .where(TokenMarketSnapshot.ingestion_run_id == run_id_2)
                    )
                ) == 1
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(PoolSnapshot)
                        .where(PoolSnapshot.ingestion_run_id == run_id_2)
                    )
                ) == 1
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(OhlcvCandle)
                        .where(OhlcvCandle.ingestion_run_id == run_id_2)
                    )
                ) == 3
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(PoolTrade)
                        .where(PoolTrade.ingestion_run_id == run_id_2)
                    )
                ) == 3
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(TokenHolderSnapshot)
                        .where(TokenHolderSnapshot.ingestion_run_id == run_id_2)
                    )
                ) == 3
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(NewsItem)
                        .where(NewsItem.ingestion_run_id == run_id_2)
                    )
                ) == 3

                # Assert zero silent rounding on 36-decimal raw trade volume
                stored_vol = await session.scalar(
                    select(PoolTrade.pool_volume_usd).where(
                        PoolTrade.external_trade_id == sample_trades[0]["id"]
                    )
                )
                assert stored_vol == expected_exact_trade_vol

                # Verify polymorphic evidence validation & immutable snapshot
                report = AiReport(
                    scope_type="asset",
                    asset_id=sol_id_1,
                    status="draft",
                    title="Test Evidence Report",
                    report_json={"summary": "grounded"},
                    model_name="gemini-2.5-pro",
                )
                session.add(report)
                await session.flush()

                ev = await attach_report_evidence(
                    session,
                    report_id=report.id,
                    evidence_type="token_market_snapshot",
                    source="coingecko",
                    record_id=str(snap_id_1),
                    observed_at=observed_at,
                    evidence_snapshot={"aggregated_price_usd": "0.999711"},
                )
                assert ev.evidence_snapshot["aggregated_price_usd"] == "0.999711"

                # Dangling reference must be rejected
                with pytest.raises(ValueError, match="Dangling evidence reference"):
                    await validate_evidence_reference(
                        session,
                        evidence_type="token_market_snapshot",
                        record_id="999999999",
                    )

                # External reference without source_url must be rejected
                with pytest.raises(ValueError, match="source_url"):
                    await validate_evidence_reference(
                        session,
                        evidence_type="external_reference",
                        record_id=None,
                        source_url=None,
                    )

                # Approval & publication workflow records persist cleanly
                session.add(
                    ReportApproval(report_id=report.id, reviewer="analyst_1", decision="approved")
                )
                session.add(
                    ReportPublication(report_id=report.id, channel="web", status="pending")
                )
                await session.flush()

            # Roll back outer transaction so dev DB remains clean
            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_holder_account_vs_owner_check_constraints() -> None:
    """Verify DB CHECK constraints prevent conflating token accounts with wallet owners."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    observed_at = datetime(2026, 12, 8, 17, 20, 0, tzinfo=timezone.utc)

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            async with session_factory(bind=conn) as session:
                asset = await upsert_asset(
                    session,
                    mint_address="So11111111111111111111111111111111111111112",
                    symbol="SOL",
                )

                # wallet_owner without owner_address must fail CHECK constraint
                async with session.begin_nested():
                    session.add(
                        TokenHolderSnapshot(
                            asset_id=asset.id,
                            subject_type="wallet_owner",
                            subject_address="5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1",
                            owner_address=None,
                            source="solana_rpc",
                            observed_at=observed_at,
                        )
                    )
                    with pytest.raises(IntegrityError):
                        await session.flush()

                # token_account without token_account_address must fail CHECK constraint
                async with session.begin_nested():
                    session.add(
                        TokenHolderSnapshot(
                            asset_id=asset.id,
                            subject_type="token_account",
                            subject_address="5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1",
                            token_account_address=None,
                            source="solana_rpc",
                            observed_at=observed_at,
                        )
                    )
                    with pytest.raises(IntegrityError):
                        await session.flush()

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_append_only_evidence_and_approvals_enforced_for_smip_app() -> None:
    """Verify PostgreSQL blocks UPDATE/DELETE on report_evidence and report_approvals for smip_app."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    observed_at = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            current_user = (await conn.execute(text("SELECT current_user"))).scalar_one()
            assert current_user == "smip_app"

            async with session_factory(bind=conn) as session:
                asset = await upsert_asset(
                    session,
                    mint_address="So11111111111111111111111111111111111111112",
                    symbol="SOL",
                )
                snap = await upsert_token_market_snapshot(
                    session,
                    asset_id=asset.id,
                    source="coingecko",
                    observed_at=observed_at,
                    aggregated_price_usd=Decimal("59.2158267699592"),
                )
                report = AiReport(
                    scope_type="asset",
                    asset_id=asset.id,
                    status="in_review",
                    title="Immutability Verification Report",
                    report_json={"summary": "verified"},
                    model_name="gemini-2.5-pro",
                )
                session.add(report)
                await session.flush()

                # 1. Evidence insertion succeeds (including multiple evidence records)
                ev1 = await attach_report_evidence(
                    session,
                    report_id=report.id,
                    evidence_type="token_market_snapshot",
                    source="coingecko",
                    record_id=str(snap.id),
                    observed_at=observed_at,
                    evidence_snapshot={"aggregated_price_usd": "59.2158267699592"},
                )
                ev2 = await attach_report_evidence(
                    session,
                    report_id=report.id,
                    evidence_type="external_reference",
                    source="coingecko",
                    source_url="https://www.coingecko.com/en/coins/solana",
                    evidence_snapshot={"note": "supporting external context"},
                )
                assert ev1.id != ev2.id

                # 2. Updating an existing evidence record fails
                with pytest.raises(DBAPIError):
                    async with session.begin_nested():
                        await session.execute(
                            update(ReportEvidence)
                            .where(ReportEvidence.id == ev1.id)
                            .values(evidence_snapshot={"tampered": True})
                        )

                with pytest.raises(DBAPIError):
                    async with session.begin_nested():
                        await session.execute(
                            update(ReportEvidence)
                            .where(ReportEvidence.id == ev1.id)
                            .values(source="tampered_source")
                        )

                # 3. Deleting an existing evidence record fails
                with pytest.raises(DBAPIError):
                    async with session.begin_nested():
                        await session.execute(
                            delete(ReportEvidence).where(ReportEvidence.id == ev1.id)
                        )

                # 4. Inserting approval decisions succeeds (including subsequent correction)
                approval1 = ReportApproval(
                    report_id=report.id,
                    reviewer="analyst_1",
                    decision="changes_requested",
                    notes="Needs liquidity breakdown",
                )
                session.add(approval1)
                await session.flush()

                approval2 = ReportApproval(
                    report_id=report.id,
                    reviewer="analyst_1",
                    decision="approved",
                    notes="Subsequent superseding approval after revision",
                )
                session.add(approval2)
                await session.flush()
                assert approval1.id != approval2.id

                # 5. Updating an existing approval decision fails
                with pytest.raises(DBAPIError):
                    async with session.begin_nested():
                        await session.execute(
                            update(ReportApproval)
                            .where(ReportApproval.id == approval1.id)
                            .values(decision="approved")
                        )

                # 6. Deleting an existing approval decision fails
                with pytest.raises(DBAPIError):
                    async with session.begin_nested():
                        await session.execute(
                            delete(ReportApproval).where(ReportApproval.id == approval1.id)
                        )

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_raw_api_response_traceability_and_upsert_update() -> None:
    """Verify all 6 observation tables link to raw_api_responses.id and update it on idempotent upsert."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    observed_at = datetime(2026, 12, 9, 13, 0, 0, tzinfo=timezone.utc)

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            async with session_factory(bind=conn) as session:
                run = await start_ingestion_run(session, job_name="traceability_test", source="onchain")
                raw1 = await record_raw_api_response(
                    session,
                    ingestion_run_id=run.id,
                    source="onchain",
                    endpoint="GET /test/v1",
                    payload={"attempt": 1},
                    http_status=200,
                )
                raw2 = await record_raw_api_response(
                    session,
                    ingestion_run_id=run.id,
                    source="onchain",
                    endpoint="GET /test/v1",
                    payload={"attempt": 2},
                    http_status=200,
                )

                asset = await upsert_asset(
                    session,
                    mint_address="So11111111111111111111111111111111111111112",
                    symbol="SOL",
                )
                dex = await upsert_dex(session, slug="raydium", name="Raydium")
                pool = await upsert_pool(
                    session,
                    pool_address="58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2",
                    dex_id=dex.id,
                    name="SOL / USDC",
                )

                async def write_all_six(raw_id: int | None) -> None:
                    await upsert_token_market_snapshot(
                        session,
                        asset_id=asset.id,
                        ingestion_run_id=run.id,
                        raw_api_response_id=raw_id,
                        source="coingecko",
                        observed_at=observed_at,
                        aggregated_price_usd=Decimal("59.25"),
                    )
                    await upsert_pool_snapshot(
                        session,
                        pool_id=pool.id,
                        ingestion_run_id=run.id,
                        raw_api_response_id=raw_id,
                        source="onchain",
                        observed_at=observed_at,
                        pool_base_price_usd=Decimal("59.21"),
                        pool_liquidity_usd=Decimal("9500000"),
                    )
                    await upsert_ohlcv_candles(
                        session,
                        [
                            {
                                "pool_id": pool.id,
                                "ingestion_run_id": run.id,
                                "raw_api_response_id": raw_id,
                                "timeframe": "hour",
                                "open_time": observed_at,
                                "open": Decimal("59.0"),
                                "high": Decimal("59.5"),
                                "low": Decimal("58.9"),
                                "close": Decimal("59.2"),
                                "pool_volume_usd": Decimal("12345.67"),
                                "source": "onchain",
                            }
                        ],
                    )
                    await upsert_pool_trades(
                        session,
                        [
                            {
                                "pool_id": pool.id,
                                "ingestion_run_id": run.id,
                                "raw_api_response_id": raw_id,
                                "external_trade_id": "trace_test_trade_1",
                                "tx_hash": "3BhJwMe9uFqzFaKxxgNjL2SyPXFc5Wq1Z9kZDxxJwW8VnHgn2t2EnD2DZKKjNknt6qWCQKCosCzaeq6vbpzBkcdy",
                                "kind": "buy",
                                "pool_volume_usd": Decimal("100.5"),
                                "traded_at": observed_at,
                                "source": "onchain",
                            }
                        ],
                    )
                    await upsert_token_holder_snapshots(
                        session,
                        [
                            {
                                "asset_id": asset.id,
                                "ingestion_run_id": run.id,
                                "raw_api_response_id": raw_id,
                                "subject_type": "provider_unclassified",
                                "subject_address": "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1",
                                "rank": 1,
                                "amount": Decimal("1000"),
                                "source": "onchain",
                                "observed_at": observed_at,
                            }
                        ],
                    )
                    await upsert_news_items(
                        session,
                        [
                            {
                                "ingestion_run_id": run.id,
                                "raw_api_response_id": raw_id,
                                "url": "https://example.com/smip-traceability-test",
                                "title": "Traceability Test",
                                "related_coin_ids": ["solana"],
                                "published_at": observed_at,
                                "source": "coingecko",
                            }
                        ],
                    )

                # Initial write linked to raw1
                await write_all_six(raw1.id)
                for model_cls in (
                    TokenMarketSnapshot,
                    PoolSnapshot,
                    OhlcvCandle,
                    PoolTrade,
                    TokenHolderSnapshot,
                    NewsItem,
                ):
                    assert (
                        await session.scalar(
                            select(model_cls.raw_api_response_id).where(model_cls.ingestion_run_id == run.id)
                        )
                    ) == raw1.id

                # Idempotent upsert updates raw_api_response_id to raw2 without duplicating rows
                await write_all_six(raw2.id)
                for model_cls in (
                    TokenMarketSnapshot,
                    PoolSnapshot,
                    OhlcvCandle,
                    PoolTrade,
                    TokenHolderSnapshot,
                    NewsItem,
                ):
                    assert (
                        await session.scalar(
                            select(func.count())
                            .select_from(model_cls)
                            .where(model_cls.ingestion_run_id == run.id)
                        )
                    ) == 1
                    assert (
                        await session.scalar(
                            select(model_cls.raw_api_response_id).where(model_cls.ingestion_run_id == run.id)
                        )
                    ) == raw2.id

                # Backward-compatible NULL raw_api_response_id also works
                await write_all_six(None)
                assert (
                    await session.scalar(
                        select(TokenMarketSnapshot.raw_api_response_id).where(
                            TokenMarketSnapshot.ingestion_run_id == run.id
                        )
                    )
                ) is None

            await trans.rollback()
    finally:
        await engine.dispose()

