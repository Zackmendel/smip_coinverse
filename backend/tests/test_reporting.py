from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from types import SimpleNamespace
import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import DatabaseSettings, get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url, create_session_factory
from backend.main import create_app
from backend.models.intelligence import ReportApproval, ReportEvidence, ReportPublication
from backend.reporting import (
    EVIDENCE_FIELD_UNITS,
    PROMPT_VERSION,
    EvidenceItem,
    EvidencePackage,
    GeminiReportClient,
    GeneratedReportContent,
    NumericClaim,
    ReportGenerationError,
    ReportValidationError,
    extract_statement_numbers,
    generate_and_persist_report,
    max_display_rounding_tolerance,
    parse_and_validate_report_json,
    select_evidence_package,
    validate_report_against_evidence,
)
from backend.reporting.evidence_selector import _EvidenceBuilder

SOL_MINT = "So11111111111111111111111111111111111111112"
SOL_USDC_POOL = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
T0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


def _sample_report_dict(
    *,
    scope: str = "market",
    report_freshness: str = "current",
    confidence: str = "low",
    as_of: datetime = T0,
    evidence_ids: list[str] | None = None,
    numeric_claims: list[dict] | None = None,
    statement: str = "Aggregated SOL market price was observed at $62.42 in the CoinGecko snapshot.",
    executive_summary: str = "Aggregated SOL market data and Raydium pool snapshots showed calm trading conditions.",
) -> dict:
    ids = evidence_ids or ["EV-001"]
    claims = (
        numeric_claims
        if numeric_claims is not None
        else [
            {
                "metric": "sol_aggregated_price",
                "value": "62.42",
                "unit": "usd",
                "evidence_id": ids[0],
                "evidence_field": "aggregated_price_usd",
            }
        ]
    )
    return {
        "title": "Solana Market Conditions Draft Report",
        "scope": scope,
        "report_freshness": report_freshness,
        "generated_at": (T0 + timedelta(minutes=1)).isoformat(),
        "as_of": as_of.isoformat(),
        "executive_summary": executive_summary,
        "market_conditions": "Observed prices remained stable across the sampled snapshots.",
        "key_observations": [
            {
                "statement": statement,
                "classification": "fact",
                "evidence_ids": ids,
                "numeric_claims": claims,
            }
        ],
        "positive_developments": [],
        "risk_factors": [
            {
                "statement": "Historical depth is limited to recent snapshots.",
                "classification": "interpretation",
                "evidence_ids": ids,
                "numeric_claims": [],
            }
        ],
        "intelligence_events": [],
        "limitations": (
            ["Data is stale (historical snapshot only); wallet-owner concentration unavailable."]
            if report_freshness == "historical_stale"
            else ["Limited historical window; wallet-owner concentration unavailable."]
        ),
        "confidence": confidence,
        "evidence_references": ids,
    }


def _sample_package(
    *,
    scope: str = "market",
    report_freshness: str = "current",
    as_of: datetime = T0,
) -> EvidencePackage:
    item1 = EvidenceItem(
        evidence_id="EV-001",
        evidence_type="token_market_snapshot",
        source="coingecko",
        record_id="1",
        observed_at=as_of,
        ingested_at=as_of,
        ingestion_run_id=None,
        raw_api_response_id=10,
        source_url=None,
        snapshot={
            "aggregated_price_usd": "62.42",
            "price_change_24h_pct": "4.06576",
            "aggregated_market_cap_usd": "37067115379",
            "symbol": "SOL",
        },
    )
    item2 = EvidenceItem(
        evidence_id="EV-002",
        evidence_type="pool_snapshot",
        source="onchain",
        record_id="2",
        observed_at=as_of - timedelta(minutes=2),
        ingested_at=as_of,
        ingestion_run_id=None,
        raw_api_response_id=11,
        source_url=None,
        snapshot={
            "pool_liquidity_usd": "9860311.294",
            "pool_volume_24h_usd": "2066632.054",
            "buys_24h": 17711,
        },
    )
    return EvidencePackage(
        scope=scope,  # type: ignore[arg-type]
        as_of=as_of,
        subject_label="Solana Market Overview",
        asset_id=None,
        pool_id=None,
        items=(item1, item2),
        data_gaps=("Data is stale." if report_freshness == "historical_stale" else "Limited history.",),
        report_freshness=report_freshness,  # type: ignore[arg-type]
        latest_evidence_at=as_of,
        earliest_evidence_at=as_of - timedelta(minutes=2),
    )


# ---------------------------------------------------------------------------
# Offline unit tests: Model config, overrides, and no automatic fallback
# ---------------------------------------------------------------------------


def test_default_model_is_gemini_3_8_flash_and_flash_lite_override_works(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.setenv("GEMINI_API", "test-key")
    settings = DatabaseSettings(_env_file=None)
    assert settings.gemini_model == "gemini-3.8-flash"

    default_client = GeminiReportClient(settings)
    assert default_client.model_name == "gemini-3.8-flash"

    lite_client = GeminiReportClient(settings, model_name="gemini-3.1-flash-lite")
    assert lite_client.model_name == "gemini-3.1-flash-lite"


@pytest.mark.asyncio
async def test_no_automatic_fallback_when_primary_model_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API", "test-key")
    settings = DatabaseSettings(_env_file=None)
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(503, json={"error": "upstream unavailable"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = GeminiReportClient(settings, client=http_client)
        with pytest.raises(ReportGenerationError, match="Gemini API request failed"):
            await client.generate_report(_sample_package())

    # All retry attempts must target ONLY gemini-3.8-flash — never silently downgrade to flash-lite
    assert len(requested_urls) >= 1
    assert all("gemini-3.8-flash:generateContent" in url for url in requested_urls)
    assert not any("flash-lite" in url for url in requested_urls)


# ---------------------------------------------------------------------------
# Offline unit tests: Freshness & stale-evidence guardrails
# ---------------------------------------------------------------------------


def test_stale_report_enforces_low_confidence_as_of_and_blocks_present_tense() -> None:
    stale_pkg = _sample_package(report_freshness="historical_stale")

    # 1. Freshness mismatch (claiming 'current' on stale package) -> rejected
    wrong_freshness = GeneratedReportContent.model_validate(
        _sample_report_dict(report_freshness="current", confidence="low")
    )
    with pytest.raises(ReportValidationError, match="freshness"):
        validate_report_against_evidence(wrong_freshness, stale_pkg)

    # 2. Confidence > 'low' on stale report -> rejected
    high_conf = GeneratedReportContent.model_validate(
        _sample_report_dict(report_freshness="historical_stale", confidence="medium")
    )
    with pytest.raises(ReportValidationError, match="confidence='low'"):
        validate_report_against_evidence(high_conf, stale_pkg)

    # 3. as_of newer than latest_evidence_at -> rejected
    future_as_of = GeneratedReportContent.model_validate(
        _sample_report_dict(
            report_freshness="historical_stale",
            confidence="low",
            as_of=T0 + timedelta(hours=2),
        )
    )
    with pytest.raises(ReportValidationError, match="outside the evidence observation window"):
        validate_report_against_evidence(future_as_of, stale_pkg)

    # 4. Present-market framing on stale evidence -> rejected
    present_tense = GeneratedReportContent.model_validate(
        _sample_report_dict(
            report_freshness="historical_stale",
            confidence="low",
            executive_summary="SOL is currently trading at $62.42 with strong momentum.",
        )
    )
    with pytest.raises(ReportValidationError, match="live market conditions"):
        validate_report_against_evidence(present_tense, stale_pkg)

    # 5. Properly framed historical_stale report with confidence='low' -> passes
    valid_stale = GeneratedReportContent.model_validate(
        _sample_report_dict(report_freshness="historical_stale", confidence="low")
    )
    assert validate_report_against_evidence(valid_stale, stale_pkg) == ["EV-001"]


# ---------------------------------------------------------------------------
# Offline unit tests: Structured Decimal numeric-claim validation
# ---------------------------------------------------------------------------


def test_numeric_claims_accept_valid_exact_and_display_rounded_multi_evidence() -> None:
    pkg = _sample_package(report_freshness="current")
    report = GeneratedReportContent.model_validate(
        _sample_report_dict(
            evidence_ids=["EV-001", "EV-002"],
            statement="SOL price was $62.42 (+4.07%) while Raydium liquidity was $9,860,311.29 with 17,711 buys.",
            numeric_claims=[
                {"metric": "sol_price", "value": "62.42", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_price_usd"},
                {"metric": "sol_24h_pct", "value": "4.07", "unit": "percent", "evidence_id": "EV-001", "evidence_field": "price_change_24h_pct"},
                {"metric": "pool_liq", "value": "9860311.29", "unit": "usd", "evidence_id": "EV-002", "evidence_field": "pool_liquidity_usd"},
                {"metric": "pool_buys", "value": "17711", "unit": "count", "evidence_id": "EV-002", "evidence_field": "buys_24h"},
            ],
        )
    )
    assert validate_report_against_evidence(report, pkg) == ["EV-001", "EV-002"]


def test_numeric_claims_reject_inaccurate_values_percentages_wrong_fields_and_floats() -> None:
    pkg = _sample_package(report_freshness="current")

    # 1. Raw float rejected at schema level
    with pytest.raises(ValidationError, match="not float"):
        NumericClaim.model_validate(
            {"metric": "p", "value": 62.42, "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_price_usd"}
        )

    # 2. Inaccurate USD price ($65.00 vs $62.42) -> rejected
    bad_usd = GeneratedReportContent.model_validate(
        _sample_report_dict(
            numeric_claims=[
                {"metric": "sol_price", "value": "65.00", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_price_usd"}
            ]
        )
    )
    with pytest.raises(ReportValidationError, match="NumericClaim mismatch"):
        validate_report_against_evidence(bad_usd, pkg)

    # 3. Inaccurate percentage (4.50% vs 4.06576%) -> rejected
    bad_pct = GeneratedReportContent.model_validate(
        _sample_report_dict(
            numeric_claims=[
                {"metric": "sol_pct", "value": "4.50", "unit": "percent", "evidence_id": "EV-001", "evidence_field": "price_change_24h_pct"}
            ]
        )
    )
    with pytest.raises(ReportValidationError, match="NumericClaim mismatch"):
        validate_report_against_evidence(bad_pct, pkg)

    # 4. Wrong evidence_field (unsupported field) -> rejected
    wrong_field = GeneratedReportContent.model_validate(
        _sample_report_dict(
            numeric_claims=[
                {"metric": "sol_price", "value": "62.42", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "nonexistent_field"}
            ]
        )
    )
    with pytest.raises(ReportValidationError, match="unsupported evidence_field 'nonexistent_field'"):
        validate_report_against_evidence(wrong_field, pkg)

    # 5. Factual statement citing $62.42 without structured numeric_claims -> rejected
    missing_claims = GeneratedReportContent.model_validate(
        _sample_report_dict(
            statement="SOL price was $62.42 in the latest snapshot.",
            numeric_claims=[],
        )
    )
    with pytest.raises(ReportValidationError, match="without structured numeric_claims"):
        validate_report_against_evidence(missing_claims, pkg)


def test_step_3_2_2_exact_display_rounding_tolerances_and_units() -> None:
    assert max_display_rounding_tolerance("usd", 2) == Decimal("0.005")
    assert max_display_rounding_tolerance("usd", 0) == Decimal("0.5")
    assert max_display_rounding_tolerance("percent", 2) == Decimal("0.005")
    assert max_display_rounding_tolerance("count", 0) == Decimal("0")
    assert EVIDENCE_FIELD_UNITS["aggregated_price_usd"] == "usd"
    assert EVIDENCE_FIELD_UNITS["pool_liquidity_usd"] == "usd"
    assert EVIDENCE_FIELD_UNITS["price_change_24h_pct"] == "percent"
    assert EVIDENCE_FIELD_UNITS["buys_24h"] == "count"

    pkg = _sample_package(report_freshness="current")

    # Excessive USD rounding at 2 dp: 9860311.30 vs 9860311.294 (diff=0.006 > 0.005) -> REJECTED
    bad_usd_2dp = GeneratedReportContent.model_validate(
        _sample_report_dict(
            evidence_ids=["EV-002"],
            statement="Raydium pool liquidity was $9,860,311.30.",
            numeric_claims=[
                {"metric": "liq", "value": "9860311.30", "unit": "usd", "evidence_id": "EV-002", "evidence_field": "pool_liquidity_usd", "display_precision": 2}
            ],
        )
    )
    with pytest.raises(ReportValidationError, match="NumericClaim mismatch"):
        validate_report_against_evidence(bad_usd_2dp, pkg)

    # Whole-dollar USD rounding: 9860311 vs 9860311.294 (diff=0.294 <= 0.5) -> ACCEPTED
    ok_usd_0dp = GeneratedReportContent.model_validate(
        _sample_report_dict(
            evidence_ids=["EV-002"],
            statement="Raydium pool liquidity was $9,860,311.",
            numeric_claims=[
                {"metric": "liq", "value": "9860311", "unit": "usd", "evidence_id": "EV-002", "evidence_field": "pool_liquidity_usd", "display_precision": 0}
            ],
        )
    )
    assert validate_report_against_evidence(ok_usd_0dp, pkg) == ["EV-002"]

    # Whole-dollar USD off by > 0.5: 9860312 vs 9860311.294 (diff=0.706 > 0.5) -> REJECTED
    bad_usd_0dp = GeneratedReportContent.model_validate(
        _sample_report_dict(
            evidence_ids=["EV-002"],
            statement="Raydium pool liquidity was $9,860,312.",
            numeric_claims=[
                {"metric": "liq", "value": "9860312", "unit": "usd", "evidence_id": "EV-002", "evidence_field": "pool_liquidity_usd", "display_precision": 0}
            ],
        )
    )
    with pytest.raises(ReportValidationError, match="NumericClaim mismatch"):
        validate_report_against_evidence(bad_usd_0dp, pkg)

    # Percentage boundary at 2 dp: 4.06 vs 4.06576 (diff=0.00576 > 0.005) -> REJECTED
    bad_pct_boundary = GeneratedReportContent.model_validate(
        _sample_report_dict(
            evidence_ids=["EV-001"],
            statement="SOL 24-hour change was 4.06%.",
            numeric_claims=[
                {"metric": "pct", "value": "4.06", "unit": "percent", "evidence_id": "EV-001", "evidence_field": "price_change_24h_pct", "display_precision": 2}
            ],
        )
    )
    with pytest.raises(ReportValidationError, match="NumericClaim mismatch"):
        validate_report_against_evidence(bad_pct_boundary, pkg)

    # Incorrect unit for valid evidence field -> REJECTED
    wrong_unit = GeneratedReportContent.model_validate(
        _sample_report_dict(
            evidence_ids=["EV-001"],
            statement="SOL price was 62.42%.",
            numeric_claims=[
                {"metric": "p", "value": "62.42", "unit": "percent", "evidence_id": "EV-001", "evidence_field": "aggregated_price_usd"}
            ],
        )
    )
    with pytest.raises(ReportValidationError, match="unit mismatch"):
        validate_report_against_evidence(wrong_unit, pkg)


def test_step_3_2_2_statement_contradiction_unstructured_counts_and_temporal_integrity() -> None:
    pkg = _sample_package(report_freshness="current")

    # 1. Numeric prose contradicting a valid NumericClaim -> REJECTED
    contradicting = GeneratedReportContent.model_validate(
        _sample_report_dict(
            evidence_ids=["EV-001"],
            statement="SOL aggregated price was $99.99 in the snapshot.",
            numeric_claims=[
                {"metric": "p", "value": "62.42", "unit": "usd", "evidence_id": "EV-001", "evidence_field": "aggregated_price_usd"}
            ],
        )
    )
    with pytest.raises(ReportValidationError, match="not matching any validated NumericClaim"):
        validate_report_against_evidence(contradicting, pkg)

    # 2. Unstructured factual count/ratio without numeric_claims -> REJECTED
    unstructured_count = GeneratedReportContent.model_validate(
        _sample_report_dict(
            evidence_ids=["EV-002"],
            statement="Raydium recorded 17,711 buys over 24 hours.",
            numeric_claims=[],
        )
    )
    with pytest.raises(ReportValidationError, match="without structured numeric_claims"):
        validate_report_against_evidence(unstructured_count, pkg)

    # 3. Incorrect as_of outside evidence window -> REJECTED
    bad_as_of = GeneratedReportContent.model_validate(
        _sample_report_dict(
            report_freshness="current",
            as_of=T0 - timedelta(hours=1),
        )
    )
    with pytest.raises(ReportValidationError, match="outside the evidence observation window"):
        validate_report_against_evidence(bad_as_of, pkg)

    # 4. Mixed fresh + stale evidence MUST classify as historical_stale (never current)
    builder = _EvidenceBuilder(checked_at=T0)
    builder.add(
        evidence_type="news_item",
        source="coingecko",
        record_id="1",
        observed_at=T0 - timedelta(minutes=5),
        ingested_at=T0,
        ingestion_run_id=None,
        raw_api_response_id=1,
        snapshot={"title": "Recent news"},
    )
    builder.check_freshness("news_items", T0 - timedelta(minutes=5), "news")
    builder.add(
        evidence_type="token_market_snapshot",
        source="coingecko",
        record_id="2",
        observed_at=T0 - timedelta(hours=10),
        ingested_at=T0,
        ingestion_run_id=None,
        raw_api_response_id=2,
        snapshot={"aggregated_price_usd": "62.42"},
    )
    builder.check_freshness("token_market_snapshots", T0 - timedelta(hours=10), "market")
    mixed_pkg = builder.build_package(scope="market", subject_label="Mixed", asset_id=None, pool_id=None)
    assert mixed_pkg.report_freshness == "historical_stale"
    assert mixed_pkg.earliest_evidence_at == T0 - timedelta(hours=10)
    assert mixed_pkg.latest_evidence_at == T0 - timedelta(minutes=5)

    # 5. Stale report missing staleness disclosure in limitations -> REJECTED
    stale_pkg = _sample_package(report_freshness="historical_stale")
    no_stale_lim = _sample_report_dict(report_freshness="historical_stale", confidence="low")
    no_stale_lim["limitations"] = ["Only two tokens tracked."]
    with pytest.raises(ReportValidationError, match="freshness/staleness disclosure"):
        validate_report_against_evidence(GeneratedReportContent.model_validate(no_stale_lim), stale_pkg)


def test_parse_and_validate_report_json_and_unknown_ids() -> None:
    with pytest.raises(ReportGenerationError, match="invalid JSON"):
        parse_and_validate_report_json("{not valid json")

    pkg = _sample_package(report_freshness="current")
    hallucinated = GeneratedReportContent.model_validate(
        _sample_report_dict(
            evidence_ids=["EV-999"],
            numeric_claims=[
                {"metric": "sol_price", "value": "62.42", "unit": "usd", "evidence_id": "EV-999", "evidence_field": "aggregated_price_usd"}
            ],
        )
    )
    with pytest.raises(ReportValidationError, match="EV-999"):
        validate_report_against_evidence(hallucinated, pkg)


@pytest.mark.asyncio
async def test_gemini_client_sends_key_in_header_not_url_and_parses_structured_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API", "test-gemini-secret-key")
    settings = DatabaseSettings(_env_file=None)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": json.dumps(_sample_report_dict(scope="market", evidence_ids=["EV-001"]))}]
                        }
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = GeminiReportClient(settings, client=http_client)
        report = await client.generate_report(_sample_package(scope="market"))

    assert client.model_name == "gemini-3.8-flash"
    assert report.title == "Solana Market Conditions Draft Report"
    assert len(seen) == 1
    assert seen[0].headers.get("x-goog-api-key") == "test-gemini-secret-key"
    assert "test-gemini-secret-key" not in str(seen[0].url)


@pytest.mark.asyncio
async def test_reports_api_endpoints_registered_and_read_only() -> None:
    app = create_app(engine=SimpleNamespace())  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        spec = (await client.get("/openapi.json")).json()

    paths = spec["paths"]
    assert list(paths["/api/v1/reports"].keys()) == ["get"]
    assert list(paths["/api/v1/reports/{report_id}"].keys()) == ["get"]


# ---------------------------------------------------------------------------
# PostgreSQL integration tests (mocked Gemini against live local Postgres)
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


class _MockGeminiClient:
    model_name = "gemini-3.8-flash-mock"
    prompt_version = PROMPT_VERSION

    def __init__(self, *, hallucinate_id: bool = False) -> None:
        self._hallucinate_id = hallucinate_id

    async def generate_report(self, package: EvidencePackage) -> GeneratedReportContent:
        if self._hallucinate_id:
            return GeneratedReportContent.model_validate(
                _sample_report_dict(
                    scope=package.scope,
                    report_freshness=package.report_freshness,
                    as_of=package.as_of,
                    evidence_ids=["EV-999"],
                    numeric_claims=[
                        {"metric": "p", "value": "62.42", "unit": "usd", "evidence_id": "EV-999", "evidence_field": "aggregated_price_usd"}
                    ],
                )
            )
        first = package.items[0]
        price_val = str(first.snapshot.get("aggregated_price_usd", "62.42"))
        return GeneratedReportContent.model_validate(
            _sample_report_dict(
                scope=package.scope,
                report_freshness=package.report_freshness,
                confidence="low",
                as_of=package.as_of,
                evidence_ids=[first.evidence_id],
                statement=f"Aggregated SOL market price was observed at ${price_val} in the CoinGecko snapshot.",
                numeric_claims=[
                    {
                        "metric": "sol_price",
                        "value": price_val,
                        "unit": "usd",
                        "evidence_id": first.evidence_id,
                        "evidence_field": "aggregated_price_usd",
                    }
                ],
            )
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_evidence_selector_all_three_scopes_and_freshness_classification() -> None:
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    future_as_of = datetime.now(timezone.utc) + timedelta(hours=24)

    try:
        async with session_factory() as session:
            # Future checked_at -> deterministically classified as historical_stale
            mkt_pkg = await select_evidence_package(session, scope="market", as_of=future_as_of)
            assert mkt_pkg.scope == "market"
            assert mkt_pkg.report_freshness == "historical_stale"
            assert mkt_pkg.latest_evidence_at is not None
            assert mkt_pkg.as_of == mkt_pkg.latest_evidence_at

            # Checking right at latest_evidence_at -> deterministically classified as current
            fresh_pkg = await select_evidence_package(session, scope="market", as_of=mkt_pkg.latest_evidence_at)
            assert fresh_pkg.report_freshness == "current"

            asset_pkg = await select_evidence_package(session, scope="asset", mint_address=SOL_MINT)
            assert asset_pkg.scope == "asset"
            assert asset_pkg.asset_id is not None
            assert any("Wrapped SOL" in gap for gap in asset_pkg.data_gaps)

            pool_pkg = await select_evidence_package(session, scope="pool", pool_address=SOL_USDC_POOL)
            assert pool_pkg.scope == "pool"
            assert pool_pkg.pool_id is not None
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_generate_persist_draft_report_with_freshness_and_numeric_claims() -> None:
    engine = await _require_live_engine()
    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            scoped_factory = async_sessionmaker(
                bind=conn,
                class_=AsyncSession,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )

            with pytest.raises(ReportValidationError, match="EV-999"):
                await generate_and_persist_report(
                    scoped_factory,
                    scope="market",
                    gemini_client=_MockGeminiClient(hallucinate_id=True),
                )

            result = await generate_and_persist_report(
                scoped_factory,
                scope="asset",
                mint_address=SOL_MINT,
                gemini_client=_MockGeminiClient(),
            )
            assert result.status == "draft"
            assert result.prompt_version == PROMPT_VERSION

            async with scoped_factory() as session:
                ev_count = await session.scalar(
                    select(func.count()).select_from(ReportEvidence).where(ReportEvidence.report_id == result.report_id)
                )
                assert ev_count == result.evidence_count
                assert (await session.scalar(select(func.count()).select_from(ReportApproval).where(ReportApproval.report_id == result.report_id))) == 0
                assert (await session.scalar(select(func.count()).select_from(ReportPublication).where(ReportPublication.report_id == result.report_id))) == 0

            app = create_app(engine=engine)
            app.state.engine = engine
            app.state.session_factory = scoped_factory
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                detail = await client.get(f"/api/v1/reports/{result.report_id}")
                assert detail.status_code == 200
                body = detail.json()
                assert body["status"] == "draft"
                assert body["report_json"]["report_freshness"] in ("current", "historical_stale")
                assert body["report_json"]["latest_evidence_at"] is not None

            await trans.rollback()
    finally:
        await engine.dispose()
