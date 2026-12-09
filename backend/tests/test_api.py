from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
import uuid
import httpx
import pytest
from sqlalchemy import text

from backend.api.deps import get_engine, get_session
from backend.config import get_database_settings
from backend.db.health import DatabaseHealthResult, check_database_health
from backend.db.session import create_engine_from_url, create_session_factory
from backend.intelligence.types import DetectedEvent
from backend.main import create_app
from backend.repositories.intelligence import insert_intelligence_event_idempotent

SOL_MINT = "So11111111111111111111111111111111111111112"
SOL_USDC_POOL = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
T0 = datetime(2026, 12, 9, 13, 30, 0, tzinfo=timezone.utc)


def _make_offline_app():
    app = create_app(engine=SimpleNamespace())  # type: ignore[arg-type]

    async def _fake_session():
        yield SimpleNamespace()

    app.dependency_overrides[get_session] = _fake_session
    app.dependency_overrides[get_engine] = lambda: SimpleNamespace()
    return app


# ---------------------------------------------------------------------------
# Offline unit tests (no PostgreSQL required)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_openapi_schema_exposes_all_v1_endpoints() -> None:
    app = _make_offline_app()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    paths = set(resp.json()["paths"].keys())
    expected = {
        "/health",
        "/api/v1/market/overview",
        "/api/v1/assets",
        "/api/v1/assets/{mint}",
        "/api/v1/assets/{mint}/market",
        "/api/v1/assets/{mint}/pools",
        "/api/v1/pools",
        "/api/v1/pools/{address}",
        "/api/v1/pools/{address}/ohlcv",
        "/api/v1/pools/{address}/trades",
        "/api/v1/intelligence/events",
        "/api/v1/intelligence/events/{event_id}",
        "/api/v1/news",
    }
    assert expected.issubset(paths)


@pytest.mark.asyncio
async def test_health_endpoint_ok_and_degraded_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _make_offline_app()

    async def fake_ok(_engine):
        return DatabaseHealthResult(ok=True, latency_ms=1.25, detail="connected")

    monkeypatch.setattr("backend.api.routes.health.check_database_health", fake_ok)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        ok_resp = await client.get("/health")
    assert ok_resp.status_code == 200
    assert ok_resp.headers["cache-control"] == "no-store"
    assert ok_resp.headers["x-content-type-options"] == "nosniff"
    assert ok_resp.headers["x-frame-options"] == "DENY"
    assert ok_resp.json()["status"] == "ok"

    async def fake_fail(_engine):
        return DatabaseHealthResult(ok=False, latency_ms=5.0, detail="database unavailable")

    monkeypatch.setattr("backend.api.routes.health.check_database_health", fake_fail)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        fail_resp = await client.get("/health")
    assert fail_resp.status_code == 503
    assert fail_resp.headers["cache-control"] == "no-store"
    assert fail_resp.json()["database"] == "database unavailable"


@pytest.mark.asyncio
async def test_decimal_and_utc_serialization_preserves_exact_precision(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _make_offline_app()
    pool_id = uuid.uuid4()
    exact_vol = Decimal("34.771540146680833525664661607187742492")

    async def fake_get_pool(_session, address):
        return SimpleNamespace(id=pool_id, pool_address=address), None

    async def fake_list_trades(_session, **kwargs):
        trade = SimpleNamespace(
            id=1,
            pool_id=pool_id,
            raw_api_response_id=10,
            external_trade_id="t1",
            tx_hash="3BhJwMe9uFqzFaKxxgNjL2SyPXFc5Wq1Z9kZDxxJwW8VnHgn2t2EnD2DZKKjNknt6qWCQKCosCzaeq6vbpzBkcdy",
            block_number=479074475,
            tx_from_address="jhFACB1tXVp4g712LtJuMC4tLb9zKaoUoG1Y8P3cQ9d",
            kind="buy",
            from_token_address=None,
            to_token_address=None,
            from_token_amount=Decimal("34.771823"),
            to_token_amount=Decimal("0.587202909"),
            price_from_usd=Decimal("0.999991865444639860431380362404"),
            price_to_usd=Decimal("59.2155447695182"),
            pool_volume_usd=exact_vol,
            is_anomalous=False,
            traded_at=T0,
            source="onchain",
            ingested_at=T0,
        )
        return [trade], 1

    monkeypatch.setattr("backend.api.routes.pools.read_repo.get_pool_by_address", fake_get_pool)
    monkeypatch.setattr("backend.api.routes.pools.read_repo.list_pool_trades", fake_list_trades)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get(f"/api/v1/pools/{SOL_USDC_POOL}/trades?limit=10&offset=0")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "public, max-age=30, stale-while-revalidate=60"
    body = resp.json()
    assert body["pagination"] == {"total": 1, "limit": 10, "offset": 0}
    # Decimal must be serialized as exact string (never float!)
    assert isinstance(body["items"][0]["pool_volume_usd"], str)
    assert body["items"][0]["pool_volume_usd"] == "34.771540146680833525664661607187742492"
    assert body["items"][0]["traded_at"].endswith("Z") or "+00:00" in body["items"][0]["traded_at"]


@pytest.mark.asyncio
async def test_missing_records_return_404_and_invalid_queries_return_422(monkeypatch: pytest.MonkeyPatch) -> None:
    app = _make_offline_app()

    async def fake_none(*args, **kwargs):
        return None

    monkeypatch.setattr("backend.api.routes.assets.read_repo.get_asset_by_mint", fake_none)
    monkeypatch.setattr("backend.api.routes.pools.read_repo.get_pool_by_address", fake_none)
    monkeypatch.setattr("backend.api.routes.intelligence.read_repo.get_intelligence_event_by_id", fake_none)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/api/v1/assets/NonExistentMint11111111111111111111111")).status_code == 404
        assert (await client.get("/api/v1/pools/NonExistentPool11111111111111111111111")).status_code == 404
        assert (await client.get(f"/api/v1/intelligence/events/{uuid.uuid4()}")).status_code == 404

        # Invalid timeframe enum -> 422
        assert (await client.get(f"/api/v1/pools/{SOL_USDC_POOL}/ohlcv?timeframe=week")).status_code == 422
        # Invalid severity enum -> 422
        assert (await client.get("/api/v1/intelligence/events?severity=urgent")).status_code == 422
        # Naive start datetime (missing timezone) -> 422
        assert (await client.get(f"/api/v1/assets/{SOL_MINT}/market?start=2026-12-09T12:00:00")).status_code == 422


# ---------------------------------------------------------------------------
# PostgreSQL integration tests (real FastAPI app against live local Postgres)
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
async def test_pg_api_read_endpoints_return_real_persisted_data() -> None:
    engine = await _require_live_engine()
    app = create_app(engine=engine)
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            overview = await client.get("/api/v1/market/overview")
            assert overview.status_code == 200
            ov_body = overview.json()
            assert len(ov_body["assets"]) >= 2
            assert len(ov_body["pools"]) >= 1

            assets = await client.get("/api/v1/assets?q=SOL&limit=10&offset=0")
            assert assets.status_code == 200
            assert assets.json()["pagination"]["total"] >= 1

            asset_detail = await client.get(f"/api/v1/assets/{SOL_MINT}")
            assert asset_detail.status_code == 200
            ad = asset_detail.json()
            assert ad["symbol"] == "SOL"
            assert ad["latest_market_snapshot"] is not None
            assert isinstance(ad["latest_market_snapshot"]["aggregated_price_usd"], str)
            assert len(ad["pools"]) >= 1

            history = await client.get(f"/api/v1/assets/{SOL_MINT}/market?limit=2&offset=0")
            assert history.status_code == 200
            assert history.json()["pagination"]["total"] >= 1
            assert len(history.json()["items"]) <= 2

            pool_detail = await client.get(f"/api/v1/pools/{SOL_USDC_POOL}")
            assert pool_detail.status_code == 200
            pd = pool_detail.json()
            assert pd["dex"]["slug"] == "raydium"
            assert len(pd["assets"]) == 2
            assert pd["latest_snapshot"] is not None

            ohlcv = await client.get(f"/api/v1/pools/{SOL_USDC_POOL}/ohlcv?timeframe=hour&limit=5&offset=0")
            assert ohlcv.status_code == 200
            assert ohlcv.json()["pagination"]["total"] >= 1
            assert len(ohlcv.json()["items"]) <= 5

            trades = await client.get(f"/api/v1/pools/{SOL_USDC_POOL}/trades?limit=5&offset=5")
            assert trades.status_code == 200
            assert trades.json()["pagination"]["offset"] == 5
            assert len(trades.json()["items"]) <= 5

            news = await client.get("/api/v1/news?limit=5&offset=0")
            assert news.status_code == 200
            assert news.json()["pagination"]["total"] >= 1
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_api_intelligence_events_filtering_and_detail() -> None:
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    app = create_app(engine=engine)
    app.state.engine = engine
    app.state.session_factory = session_factory

    dedupe_key = f"api_test_event:{uuid.uuid4()}"
    event_id: uuid.UUID | None = None
    try:
        async with session_factory() as session:
            event_id, created = await insert_intelligence_event_idempotent(
                session,
                DetectedEvent(
                    event_type="pool_volume_spike",
                    severity="warning",
                    title="API Filter Test Event",
                    summary="Synthetic event for API filtering verification",
                    metrics={"spike_ratio": Decimal("4.25")},
                    dedupe_key=dedupe_key,
                    detected_at=T0,
                ),
            )
            await session.commit()
        assert created is True and event_id is not None

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            listed = await client.get("/api/v1/intelligence/events?event_type=pool_volume_spike&severity=warning")
            assert listed.status_code == 200
            ids = [item["id"] for item in listed.json()["items"]]
            assert str(event_id) in ids

            detail = await client.get(f"/api/v1/intelligence/events/{event_id}")
            assert detail.status_code == 200
            assert detail.json()["metrics_json"]["spike_ratio"] == "4.25"

            missing = await client.get(f"/api/v1/intelligence/events/{uuid.uuid4()}")
            assert missing.status_code == 404
    finally:
        if event_id is not None:
            async with session_factory() as session:
                await session.execute(text("DELETE FROM intelligence_events WHERE id = :id"), {"id": event_id})
                await session.commit()
        await engine.dispose()
