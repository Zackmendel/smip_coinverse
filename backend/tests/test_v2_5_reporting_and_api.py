"""Focused V2.5-C3 tests for reporting evidence integration, validation, 6h triggers, and REST/editorial APIs."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import text

from backend.api.deps import get_session
from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.main import create_app
from backend.pipeline.reporting import build_v2_scheduled_triggers
from backend.reporting.evidence_selector import select_v2_evidence_package
from backend.reporting.schemas import (
    EVIDENCE_FIELD_UNITS,
    EvidenceItem,
    EvidencePackage,
    GeneratedReportContent,
    NumericClaim,
    ReportObservation,
    ReportValidationError,
    validate_report_against_evidence,
)
from backend.reporting.taxonomy import PRIMARY_REPORT_TYPES, SECONDARY_REPORT_TYPES
from backend.repositories.metrics import (
    persist_market_sentiment_snapshot,
    persist_onchain_activity_snapshot,
)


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


# ---------------------------------------------------------------------------
# Unit tests: OpenAPI routes, 6h onchain_activity trigger, and evidence validation
# ---------------------------------------------------------------------------


def test_v2_5_openapi_routes_registered_read_only() -> None:
    app = create_app()
    paths = app.openapi()["paths"]
    for path in (
        "/api/v1/sentiment/latest",
        "/api/v1/sentiment/history",
        "/api/v1/onchain/activity/latest",
        "/api/v1/onchain/activity/history",
    ):
        assert path in paths
        assert set(paths[path].keys()) == {"get"}

    latest_params = [p["name"] for p in paths["/api/v1/onchain/activity/latest"]["get"].get("parameters", [])]
    assert "scope" not in latest_params
    history_params = [p["name"] for p in paths["/api/v1/onchain/activity/history"]["get"].get("parameters", [])]
    assert "scope" in history_params


def test_v2_scheduled_triggers_enable_onchain_activity_when_fresh_snapshots_exist() -> None:
    now = datetime(2026, 12, 14, 12, 15, 0, tzinfo=timezone.utc)

    without_onchain = build_v2_scheduled_triggers(now=now, include_onchain_activity=False)
    assert "onchain_activity" not in [t.report_type for t in without_onchain]

    with_onchain = build_v2_scheduled_triggers(now=now, include_onchain_activity=True)
    types = [t.report_type for t in with_onchain]
    assert "onchain_activity" in types
    last_secondary_idx = max(i for i, t in enumerate(types) if t in SECONDARY_REPORT_TYPES)
    first_primary_idx = min(i for i, t in enumerate(types) if t in PRIMARY_REPORT_TYPES)
    assert last_secondary_idx < first_primary_idx


def test_report_validator_accepts_and_checks_v2_5_snapshot_claims() -> None:
    now = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    assert EVIDENCE_FIELD_UNITS["composite_score"] == "ratio"
    assert EVIDENCE_FIELD_UNITS["buy_transaction_share"] == "ratio"
    assert EVIDENCE_FIELD_UNITS["total_tps"] == "ratio"
    assert EVIDENCE_FIELD_UNITS["total_volume_24h_usd"] == "usd"

    pkg = EvidencePackage(
        scope="ecosystem",
        as_of=now,
        subject_label="Solana Ecosystem — Daily Brief",
        asset_id=None,
        pool_id=None,
        report_freshness="current",
        report_type="daily_brief",
        data_gaps=(),
        items=(
            EvidenceItem(
                evidence_id="E1",
                evidence_type="market_sentiment_snapshot",
                source="smip_sentiment",
                record_id="101",
                observed_at=now,
                ingested_at=now,
                ingestion_run_id=None,
                raw_api_response_id=None,
                source_url=None,
                snapshot={
                    "composite_score": "64.25",
                    "pillar_completeness": "1.00",
                    "classification": "moderately_bullish",
                    "confidence": "high",
                },
            ),
            EvidenceItem(
                evidence_id="E2",
                evidence_type="onchain_activity_snapshot",
                source="solana_rpc",
                record_id="202",
                observed_at=now,
                ingested_at=now,
                ingestion_run_id=None,
                raw_api_response_id=None,
                source_url=None,
                snapshot={
                    "activity_scope": "network",
                    "total_tps": "3120.50",
                    "sample_count": 5,
                    "epoch_progress_pct": "48.20",
                },
            ),
        ),
    )

    valid_payload = GeneratedReportContent(
        title="Solana Daily Brief — 2026-12-14",
        scope="ecosystem",
        report_freshness="current",
        generated_at=now,
        as_of=now,
        executive_summary="Composite sentiment stood at 64.25 while Solana RPC total throughput averaged 3120.50 TPS across 5 samples.",
        market_conditions="Observed Solana market conditions were moderately bullish within SMIP's tracked universe.",
        key_observations=[
            ReportObservation(
                statement="Observed composite sentiment was 64.25 (moderately_bullish) within SMIP's tracked universe.",
                classification="fact",
                evidence_ids=["E1"],
                numeric_claims=[
                    NumericClaim(
                        metric="composite_score",
                        value=Decimal("64.25"),
                        unit="ratio",
                        evidence_id="E1",
                        evidence_field="composite_score",
                        display_precision=2,
                    )
                ],
            ),
            ReportObservation(
                statement="Solana RPC total throughput averaged 3120.50 TPS across 5 performance samples.",
                classification="fact",
                evidence_ids=["E2"],
                numeric_claims=[
                    NumericClaim(
                        metric="total_tps",
                        value=Decimal("3120.50"),
                        unit="ratio",
                        evidence_id="E2",
                        evidence_field="total_tps",
                        display_precision=2,
                    ),
                    NumericClaim(
                        metric="sample_count",
                        value=Decimal("5"),
                        unit="count",
                        evidence_id="E2",
                        evidence_field="sample_count",
                        display_precision=0,
                    ),
                ],
            ),
        ],
        risk_factors=[
            ReportObservation(
                statement="Total TPS includes consensus vote transactions; non-vote TPS is deferred.",
                classification="interpretation",
                evidence_ids=["E2"],
            )
        ],
        limitations=["Tracked DEX universe is not exhaustive; social sentiment is deferred."],
        confidence="high",
    )
    validate_report_against_evidence(valid_payload, pkg)

    # Fabricated composite_score must fail deterministic validation.
    bad_payload = valid_payload.model_copy(
        update={
            "key_observations": [
                ReportObservation(
                    statement="Observed composite sentiment was 99.00.",
                    classification="fact",
                    evidence_ids=["E1"],
                    numeric_claims=[
                        NumericClaim(
                            metric="composite_score",
                            value=Decimal("99.00"),
                            unit="ratio",
                            evidence_id="E1",
                            evidence_field="composite_score",
                            display_precision=2,
                        )
                    ],
                )
            ],
            "risk_factors": [],
        }
    )
    with pytest.raises(ReportValidationError, match="NumericClaim mismatch"):
        validate_report_against_evidence(bad_payload, pkg)


# ---------------------------------------------------------------------------
# PostgreSQL integration tests: evidence selection & REST/editorial APIs
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_5_reporting_evidence_and_apis_normal_stale_and_insufficient() -> None:
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    now_utc = datetime.now(timezone.utc)

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            async with session_factory(bind=conn) as session:
                # 1. Seed 24h-prior and current fresh sentiment + dex_aggregate + network snapshots.
                prior_ts = now_utc - timedelta(hours=24)
                await persist_market_sentiment_snapshot(
                    session,
                    computed_at=prior_ts,
                    window_start=prior_ts - timedelta(hours=24),
                    window_end=prior_ts,
                    methodology_version="smip-sentiment-v1.0",
                    status="computed",
                    composite_score=Decimal("55.00"),
                    classification="neutral",
                    pillar_completeness=Decimal("1.00"),
                    confidence="high",
                    coverage_metadata={
                        "is_exhaustive": False,
                        "coverage_disclosure": "Tracked SMIP universe only.",
                    },
                )
                cur_sent, _ = await persist_market_sentiment_snapshot(
                    session,
                    computed_at=now_utc - timedelta(minutes=5),
                    window_start=now_utc - timedelta(hours=24, minutes=5),
                    window_end=now_utc - timedelta(minutes=5),
                    methodology_version="smip-sentiment-v1.0",
                    status="computed",
                    composite_score=Decimal("64.2512"),
                    classification="moderately_bullish",
                    pillar_completeness=Decimal("1.00"),
                    confidence="high",
                    contributing_indicators={"pillars": {"sol_momentum": {"score": "75.00"}}},
                    coverage_metadata={
                        "is_exhaustive": False,
                        "coverage_disclosure": "Computed across 10 tracked assets and 12 monitored pools.",
                    },
                    limitations=["bounded_tracked_universe_not_exhaustive_solana"],
                )
                cur_dex, _ = await persist_onchain_activity_snapshot(
                    session,
                    computed_at=now_utc - timedelta(minutes=5),
                    window_start=now_utc - timedelta(hours=24, minutes=5),
                    window_end=now_utc - timedelta(minutes=5),
                    activity_scope="dex_aggregate",
                    source_provider="geckoterminal",
                    is_exhaustive=False,
                    is_stale=False,
                    metrics_json={
                        "dex_aggregate": {
                            "total_volume_24h_usd": "1250000.50",
                            "buy_transaction_share": "0.5600",
                            "fresh_pools_observed_count": 12,
                        },
                        "observed_pool_trades": {
                            "window_24h": {
                                "observed_trade_count": 120,
                                "smip_anomalous_trade_count": 2,
                                "distinct_observed_tx_signers": 45,
                            }
                        },
                    },
                    coverage_metadata={
                        "is_exhaustive": False,
                        "coverage_disclosure": "Tracked DEX pools only.",
                    },
                    limitations=["tracked_dex_universe_only_not_exhaustive_solana"],
                )
                cur_net, _ = await persist_onchain_activity_snapshot(
                    session,
                    computed_at=now_utc - timedelta(minutes=5),
                    window_start=now_utc - timedelta(hours=1, minutes=5),
                    window_end=now_utc - timedelta(minutes=5),
                    activity_scope="network",
                    source_provider="solana_rpc",
                    is_exhaustive=False,
                    is_stale=False,
                    metrics_json={
                        "throughput": {
                            "total_tps": "3120.50",
                            "sample_count": 5,
                            "total_sample_period_secs": 300,
                        },
                        "epoch_telemetry": {"epoch": 750, "epoch_progress_pct": "48.20"},
                    },
                    coverage_metadata={
                        "is_exhaustive": False,
                        "coverage_disclosure": "Solana RPC current throughput telemetry only.",
                    },
                    limitations=["total_tps_includes_consensus_vote_transactions", "non_vote_tps_deferred"],
                )

                # 2. Evidence selector attaches persisted V2.5 snapshots with 24h delta & provenance.
                pkg = await select_v2_evidence_package(
                    session, report_type="daily_brief", as_of=now_utc
                )
                sent_items = [i for i in pkg.items if i.evidence_type == "market_sentiment_snapshot"]
                onchain_items = [i for i in pkg.items if i.evidence_type == "onchain_activity_snapshot"]
                assert len(sent_items) == 1
                assert sent_items[0].record_id == str(cur_sent.id)
                assert sent_items[0].snapshot["composite_score"] == "64.2512"
                assert sent_items[0].snapshot["score_change_24h"] == "9.2512"
                assert sent_items[0].snapshot["coverage_metadata"]["is_exhaustive"] is False
                assert len(onchain_items) == 2
                scopes = {i.snapshot["activity_scope"]: i for i in onchain_items}
                assert scopes["dex_aggregate"].record_id == str(cur_dex.id)
                assert scopes["dex_aggregate"].snapshot["total_volume_24h_usd"] == "1250000.50"
                assert scopes["network"].record_id == str(cur_net.id)
                assert scopes["network"].snapshot["total_tps"] == "3120.50"

                # 3. Verify REST & Editorial endpoints with exact Decimal preservation.
                app = create_app(engine=engine)

                async def _override_session():
                    yield session

                app.dependency_overrides[get_session] = _override_session
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://testserver"
                ) as client:
                    s_latest = await client.get("/api/v1/sentiment/latest")
                    assert s_latest.status_code == 200
                    s_body = s_latest.json()
                    assert s_body["section_status"] == "available"
                    assert s_body["is_stale"] is False
                    assert s_body["snapshot"]["composite_score"] == "64.2512"
                    assert s_body["snapshot"]["coverage_metadata"]["is_exhaustive"] is False

                    s_hist = await client.get("/api/v1/sentiment/history?limit=10")
                    assert s_hist.status_code == 200
                    assert s_hist.json()["pagination"]["total"] >= 2

                    o_latest = await client.get("/api/v1/onchain/activity/latest")
                    assert o_latest.status_code == 200
                    o_body = o_latest.json()
                    assert o_body["dex_aggregate"]["section_status"] == "available"
                    assert o_body["network"]["section_status"] == "available"
                    assert o_body["network"]["snapshot"]["metrics_json"]["throughput"]["total_tps"] == "3120.50"
                    assert "deferred" in o_body["deferred_metrics_note"].lower()

                    o_hist = await client.get("/api/v1/onchain/activity/history?scope=network&limit=10")
                    assert o_hist.status_code == 200
                    assert all(
                        item["activity_scope"] == "network" for item in o_hist.json()["items"]
                    )

                    # Editorial homepage sections reflect live persisted snapshots
                    ed_sent = await client.get("/api/v1/editorial/sections/market_sentiment")
                    assert ed_sent.status_code == 200
                    assert ed_sent.json()["section_status"] == "available"
                    assert ed_sent.json()["data"]["composite_score"] == "64.2512"

                    ed_onchain = await client.get("/api/v1/editorial/sections/onchain_activity")
                    assert ed_onchain.status_code == 200
                    assert ed_onchain.json()["section_status"] == "available"
                    assert ed_onchain.json()["data"]["network"]["metrics_json"]["throughput"]["total_tps"] == "3120.50"

                # 4. Now persist a newer insufficient_data sentiment snapshot & check honest handling.
                await persist_market_sentiment_snapshot(
                    session,
                    computed_at=now_utc - timedelta(minutes=1),
                    window_start=now_utc - timedelta(hours=24, minutes=1),
                    window_end=now_utc - timedelta(minutes=1),
                    methodology_version="smip-sentiment-v1.0",
                    status="insufficient_data",
                    composite_score=None,
                    classification=None,
                    pillar_completeness=Decimal("0.35"),
                    confidence="low",
                    limitations=["pillar_completeness_below_0_50"],
                )
                pkg_insuff = await select_v2_evidence_package(
                    session, report_type="daily_brief", as_of=now_utc
                )
                assert any("insufficient_data" in g for g in pkg_insuff.data_gaps)

                # 5. Stale evaluation (now_utc + 90m) marks package historical_stale and discloses gaps.
                pkg_stale = await select_v2_evidence_package(
                    session,
                    report_type="onchain_activity",
                    as_of=now_utc + timedelta(minutes=90),
                )
                assert pkg_stale.report_freshness == "historical_stale"
                assert any("market sentiment snapshot is stale" in g for g in pkg_stale.data_gaps)
                assert any("on-chain activity snapshot (dex_aggregate) is stale" in g for g in pkg_stale.data_gaps)
                assert any("on-chain activity snapshot (network) is stale" in g for g in pkg_stale.data_gaps)

            await trans.rollback()
    finally:
        await engine.dispose()
