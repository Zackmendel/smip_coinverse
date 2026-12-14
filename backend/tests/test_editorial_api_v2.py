"""Unit and PostgreSQL integration tests for V2.4 Editorial Homepage & Section APIs."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url
from backend.main import create_app
from backend.models.intelligence import AiReport, IntelligenceEvent, ReportRelation
from backend.models.onchain import NewsItem
from backend.models.registry import Asset, Dex, Pool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.repositories import editorial as editorial_repo


def test_editorial_openapi_routes_registered() -> None:
    app = create_app()
    paths = app.openapi()["paths"]
    assert set(paths["/api/v1/editorial/homepage"].keys()) == {"get"}
    assert set(paths["/api/v1/editorial/sections/{section_name}"].keys()) == {"get"}


@pytest.mark.asyncio
async def test_v2_5_sections_never_fabricate_data_when_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _none_latest(*args, **kwargs):
        return None

    monkeypatch.setattr("backend.repositories.editorial.metrics_repo.get_latest_market_sentiment_snapshot", _none_latest)
    monkeypatch.setattr("backend.repositories.editorial.metrics_repo.get_latest_onchain_activity_snapshot", _none_latest)

    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    sentiment = await editorial_repo.build_market_sentiment_section(None, now_utc=now)  # type: ignore[arg-type]
    assert sentiment["section_status"] == "empty"
    assert sentiment["data"] is None
    assert sentiment["as_of"] is None
    assert sentiment["freshness_sla_minutes"] == 60

    onchain = await editorial_repo.build_onchain_activity_section(None, now_utc=now)  # type: ignore[arg-type]
    assert onchain["section_status"] == "empty"
    assert onchain["data"] is None
    assert onchain["as_of"] is None
    assert onchain["freshness_sla_minutes"] == 60


@pytest.mark.integration
@pytest.mark.asyncio
async def test_editorial_homepage_and_sections_readiness_and_isolation_pg() -> None:
    """Verify server-assembled homepage & section APIs inside a rolled-back savepoint transaction."""
    settings = get_database_settings()
    engine = create_engine_from_url(settings.require_database_url())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip(f"PostgreSQL unavailable: {health.detail}")

    now = datetime.now(timezone.utc).replace(microsecond=0)
    run_suffix = uuid.uuid4().hex[:10]
    test_mint = f"V24Mint{run_suffix}111111111111111111111"
    test_pool_addr = f"V24Pool{run_suffix}111111111111111111111"

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            session_factory = async_sessionmaker(
                bind=conn,
                class_=AsyncSession,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )

            async with session_factory() as session:
                dex = (
                    await session.execute(select(Dex).where(Dex.slug == "raydium").limit(1))
                ).scalar_one_or_none()
                if dex is None:
                    dex = Dex(slug="raydium", name="Raydium")
                    session.add(dex)
                    await session.flush()

                asset = Asset(
                    mint_address=test_mint,
                    symbol="ED24",
                    name="Editorial V24 Token",
                    decimals=6,
                    is_active=True,
                    is_watchlist=False,
                    discovery_source="geckoterminal_trending",
                    discovered_at=now - timedelta(hours=1),
                )
                session.add(asset)
                await session.flush()

                pool = Pool(
                    pool_address=test_pool_addr,
                    dex_id=dex.id,
                    name="ED24 / USDC",
                    discovery_source="geckoterminal_new",
                    discovered_at=now - timedelta(minutes=30),
                    monitoring_status="probation",
                    monitoring_tier=3,
                    last_observed_at=now - timedelta(minutes=2),
                )
                session.add(pool)
                await session.flush()

                session.add(
                    TokenMarketSnapshot(
                        asset_id=asset.id,
                        observed_at=now - timedelta(minutes=2),
                        source="coingecko",
                        aggregated_price_usd=Decimal("3.75"),
                        aggregated_market_cap_usd=Decimal("37500000"),
                        aggregated_volume_24h_usd=Decimal("4200000"),
                        price_change_24h_pct=Decimal("24.80"),
                    )
                )
                session.add(
                    PoolSnapshot(
                        pool_id=pool.id,
                        observed_at=now - timedelta(minutes=2),
                        source="geckoterminal",
                        pool_base_price_usd=Decimal("3.76"),
                        pool_quote_price_usd=Decimal("1.00"),
                        pool_liquidity_usd=Decimal("180000"),
                        pool_volume_24h_usd=Decimal("950000"),
                        pool_volume_1h_usd=Decimal("110000"),
                        buys_24h=210,
                        sells_24h=90,
                    )
                )

                vol_event = IntelligenceEvent(
                    asset_id=asset.id,
                    pool_id=pool.id,
                    event_type="pool_volume_spike",
                    severity="warning",
                    title="ED24 / USDC Volume Spike",
                    summary="Volume surged 4.2x over baseline.",
                    metrics_json={"spike_ratio": "4.20"},
                    dedupe_key=f"v24:vol:{run_suffix}",
                    detected_at=now - timedelta(minutes=5),
                    significance_score=Decimal("76.50"),
                    significance_tier="report_worthy",
                    rule_version="v2",
                )
                session.add(vol_event)

                news = NewsItem(
                    url=f"https://example.com/v24-news-{run_suffix}",
                    title="Solana DEX Ecosystem Update",
                    source_name="ExampleDesk",
                    related_coin_ids=["solana"],
                    published_at=now - timedelta(minutes=15),
                    source="coingecko_news",
                )
                session.add(news)

                # Seed 1 published secondary report, 1 published Daily Brief synthesising it,
                # and 1 withheld report (which MUST NEVER appear on editorial endpoints).
                sec_vol = AiReport(
                    scope_type="ecosystem",
                    report_type="volume_anomalies",
                    visibility="public",
                    publication_status="published",
                    validation_status="passed",
                    slug=f"volume-anomalies-v24-{run_suffix}",
                    published_at=now + timedelta(seconds=10),
                    coverage_start_at=now - timedelta(hours=4),
                    coverage_end_at=now + timedelta(seconds=10),
                    title="Solana Volume Anomalies Brief",
                    report_json={"executive_summary": "Unusual volume concentrated in ED24 / USDC."},
                    model_name="gemini-3.8-flash-mock",
                )
                daily = AiReport(
                    scope_type="ecosystem",
                    report_type="daily_brief",
                    visibility="public",
                    publication_status="published",
                    validation_status="passed",
                    slug=f"daily-brief-v24-{run_suffix}",
                    published_at=now + timedelta(seconds=20),
                    coverage_start_at=now - timedelta(hours=24),
                    coverage_end_at=now + timedelta(seconds=20),
                    title="Solana Daily Brief — V24 Edition",
                    report_json={
                        "executive_summary": "Broad Solana DEX activity led by emerging pool momentum.",
                        "confidence": "medium",
                        "report_freshness": "current",
                        "limitations": ["Bounded eligible pool coverage."],
                    },
                    model_name="gemini-3.8-flash-mock",
                )
                withheld = AiReport(
                    scope_type="ecosystem",
                    report_type="market_update_6h",
                    visibility="public",
                    publication_status="withheld",
                    validation_status="failed",
                    slug=None,
                    published_at=None,
                    title="Withheld 6h Update",
                    report_json={"executive_summary": "Must never be exposed publicly."},
                    validation_errors_json=["NumericClaim mismatch"],
                    model_name="gemini-3.8-flash-mock",
                )
                session.add_all([sec_vol, daily, withheld])
                await session.flush()

                session.add(
                    ReportRelation(
                        report_id=daily.id,
                        relation_type="synthesises_report",
                        related_report_id=sec_vol.id,
                    )
                )
                await session.commit()

            app = create_app(settings=settings)
            app.state.engine = engine
            app.state.session_factory = session_factory
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                resp = await client.get("/api/v1/editorial/homepage")
                assert resp.status_code == 200
                body = resp.json()

                # 1. Lead Daily Brief occupies lead position with linked secondary report
                lead = body["lead_daily_brief"]
                assert lead["section_status"] == "available"
                assert lead["data"]["slug"] == daily.slug
                assert any(
                    r["slug"] == sec_vol.slug for r in lead["data"]["related_reports"]
                )

                # 2. Latest Research includes published secondary report, excludes lead & withheld
                latest = body["latest_research"]
                assert latest["section_status"] == "available"
                latest_slugs = [item["slug"] for item in latest["data"]]
                assert sec_vol.slug in latest_slugs
                assert daily.slug not in latest_slugs
                assert all(item["id"] != str(withheld.id) for item in latest["data"])

                # 3. Market Movers, Volume Anomalies, Emerging Tokens, News, Compact Snapshot populated
                assert body["market_movers"]["section_status"] in ("available", "stale")
                assert body["volume_anomalies"]["section_status"] in ("available", "stale")
                assert body["volume_anomalies"]["data"]["latest_report_slug"] == sec_vol.slug
                assert body["emerging_tokens"]["section_status"] in ("available", "stale")
                assert body["ecosystem_news"]["section_status"] in ("available", "stale")
                assert body["compact_market_snapshot"]["section_status"] in ("available", "stale")

                # 4. V2.5 sections now return live readiness envelopes (available | stale | empty)
                assert body["market_sentiment"]["section_status"] in ("available", "stale", "empty")
                assert body["onchain_activity"]["section_status"] in ("available", "stale", "empty")

                # 5. Independently queryable section endpoint
                sec_resp = await client.get("/api/v1/editorial/sections/market_sentiment")
                assert sec_resp.status_code == 200
                assert sec_resp.json()["section_status"] in ("available", "stale", "empty")

                bad_resp = await client.get("/api/v1/editorial/sections/nonexistent_section")
                assert bad_resp.status_code == 404

            await trans.rollback()
    finally:
        await engine.dispose()
