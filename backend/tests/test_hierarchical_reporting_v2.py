"""Unit and PostgreSQL integration tests for V2.3 Hierarchical Reporting Engine.

All Gemini calls are mocked — zero real Gemini API requests or Telegram messages.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import inspect
import uuid
import httpx
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url, create_session_factory
from backend.main import create_app
from backend.models.intelligence import (
    AiReport,
    IntelligenceEvent,
    ReportApproval,
    ReportEvidence,
    ReportPublication,
    ReportRelation,
)
from backend.models.onchain import NewsItem
from backend.models.provenance import ReportTriggerClaim
from backend.models.registry import Asset, Dex, Pool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.pipeline import reporting as pipeline_reporting
from backend.pipeline.reporting import (
    V2HierarchicalReportingPolicy,
    build_v2_scheduled_triggers,
    run_v2_hierarchical_report_stage,
)
from backend.reporting import service as reporting_service
from backend.reporting.gemini_client import V2_PROMPT_VERSION
from backend.reporting.schemas import (
    EvidencePackage,
    GeminiUsageMetadata,
    GeneratedReportContent,
    ReportGenerationError,
)
from backend.reporting.taxonomy import (
    PRIMARY_REPORT_TYPES,
    SECONDARY_REPORT_TYPES,
    build_report_slug,
    build_v2_trigger_key,
    compute_reporting_window,
)

TEST_MINT = "V23TestMint11111111111111111111111111111111"
TEST_POOL_ADDR = "V23TestPool11111111111111111111111111111111"


class _MockV2GeminiClient:
    model_name = "gemini-3.8-flash-mock"
    prompt_version = V2_PROMPT_VERSION

    def __init__(
        self,
        *,
        bad_numeric_for_types: set[str] | None = None,
        fail_for_types: set[str] | None = None,
    ) -> None:
        self.bad_numeric_for_types = bad_numeric_for_types or set()
        self.fail_for_types = fail_for_types or set()
        self.calls: list[tuple[str, str]] = []
        self.last_usage_metadata: GeminiUsageMetadata | None = None

    async def generate_report(self, package: EvidencePackage) -> GeneratedReportContent:
        self.calls.append((package.report_type, package.scope))
        self.last_usage_metadata = GeminiUsageMetadata(
            model_name=self.model_name,
            prompt_token_count=420,
            candidates_token_count=180,
            total_token_count=600,
        )
        if package.report_type in self.fail_for_types:
            raise ReportGenerationError(f"Simulated outage for {package.report_type}")

        first = package.items[0]
        all_ids = [item.evidence_id for item in package.items]
        claims: list[dict] = []
        statement = f"Observed {package.report_type} evidence {first.evidence_id} from {first.source}."
        classification = "interpretation"

        # Find a verifiable numeric evidence item if present
        numeric_item = next(
            (
                it
                for it in package.items
                if "aggregated_price_usd" in it.snapshot or "pool_liquidity_usd" in it.snapshot
            ),
            None,
        )
        if numeric_item is not None:
            if "aggregated_price_usd" in numeric_item.snapshot:
                field = "aggregated_price_usd"
                val = (
                    "99999999.99"
                    if package.report_type in self.bad_numeric_for_types
                    else str(numeric_item.snapshot[field])
                )
                statement = f"Aggregated token price was observed at ${val}."
            else:
                field = "pool_liquidity_usd"
                val = (
                    "999999999.99"
                    if package.report_type in self.bad_numeric_for_types
                    else str(numeric_item.snapshot[field])
                )
                statement = f"Pool liquidity was observed at ${val}."
            classification = "fact"
            claims = [
                {
                    "metric": field,
                    "value": val,
                    "unit": "usd",
                    "evidence_id": numeric_item.evidence_id,
                    "evidence_field": field,
                    "display_precision": 2,
                }
            ]
            obs_ids = [numeric_item.evidence_id]
        else:
            obs_ids = [first.evidence_id]

        # If bad_numeric requested but no numeric item existed, force an invalid evidence_id
        if package.report_type in self.bad_numeric_for_types and not claims:
            obs_ids = ["EV-999"]

        return GeneratedReportContent.model_validate(
            {
                "title": f"Solana {package.report_type.replace('_', ' ').title()} Report",
                "scope": package.scope,
                "report_freshness": package.report_freshness,
                "generated_at": (package.as_of + timedelta(seconds=30)).isoformat(),
                "as_of": package.as_of.isoformat(),
                "executive_summary": f"Deterministic evidence-backed {package.report_type} synthesis.",
                "market_conditions": "Validated observations across monitored eligible Solana pools.",
                "key_observations": [
                    {
                        "statement": statement,
                        "classification": classification,
                        "evidence_ids": obs_ids,
                        "numeric_claims": claims,
                    }
                ],
                "positive_developments": [],
                "risk_factors": [],
                "intelligence_events": [],
                "limitations": list(package.data_gaps) or ["Bounded eligible pool coverage."],
                "confidence": "low" if package.report_freshness == "historical_stale" else "medium",
                "evidence_references": all_ids,
            }
        )


# ---------------------------------------------------------------------------
# Offline Unit Tests
# ---------------------------------------------------------------------------


def test_v2_reporting_windows_and_trigger_keys() -> None:
    now = datetime(2026, 12, 14, 10, 30, 0, tzinfo=timezone.utc)  # Monday

    # Daily Brief: [2026-12-13 00:00Z, 2026-12-14 00:00Z]
    d_start, d_end = compute_reporting_window("daily_brief", now=now, daily_cutoff_hour_utc=0)
    assert d_start == datetime(2026, 12, 13, 0, 0, 0, tzinfo=timezone.utc)
    assert d_end == datetime(2026, 12, 14, 0, 0, 0, tzinfo=timezone.utc)
    assert build_v2_trigger_key("daily_brief", coverage_end_at=d_end) == "pub:daily_brief:2026-12-14"

    # 6h Market Update at 10:30Z -> aligned to 06:00Z -> [00:00Z, 06:00Z]
    m_start, m_end = compute_reporting_window("market_update_6h", now=now)
    assert m_start == datetime(2026, 12, 14, 0, 0, 0, tzinfo=timezone.utc)
    assert m_end == datetime(2026, 12, 14, 6, 0, 0, tzinfo=timezone.utc)
    assert build_v2_trigger_key("market_update_6h", coverage_end_at=m_end) == "pub:market_update_6h:2026-12-14T06"

    # 4h Volume Anomalies at 10:30Z -> aligned to 08:00Z -> [04:00Z, 08:00Z]
    v_start, v_end = compute_reporting_window("volume_anomalies", now=now)
    assert v_start == datetime(2026, 12, 14, 4, 0, 0, tzinfo=timezone.utc)
    assert v_end == datetime(2026, 12, 14, 8, 0, 0, tzinfo=timezone.utc)
    assert build_v2_trigger_key("volume_anomalies", coverage_end_at=v_end) == "pub:volume_anomalies:2026-12-14T08"

    # Weekly Review on Monday 10:30Z -> aligned to Monday 08:00Z -> 7d window
    w_start, w_end = compute_reporting_window(
        "weekly_review", now=now, weekly_review_weekday=0, weekly_review_hour_utc=8
    )
    assert w_end == datetime(2026, 12, 14, 8, 0, 0, tzinfo=timezone.utc)
    assert w_start == datetime(2026, 12, 7, 8, 0, 0, tzinfo=timezone.utc)
    assert build_v2_trigger_key("weekly_review", coverage_end_at=w_end) == "pub:weekly_review:2026-W51"

    # Event-triggered price_movement
    ev_id = uuid.uuid4()
    assert (
        build_v2_trigger_key("price_movement", coverage_end_at=now, event_id=ev_id)
        == f"pub:price_movement:event:{ev_id}"
    )


def test_permanent_slug_generation_and_revisions() -> None:
    d_end = datetime(2026, 12, 14, 0, 0, 0, tzinfo=timezone.utc)
    assert build_report_slug("daily_brief", coverage_end_at=d_end) == "daily-brief-2026-12-14"
    assert (
        build_report_slug("daily_brief", coverage_end_at=d_end, version=2)
        == "daily-brief-2026-12-14-v2"
    )

    h_end = datetime(2026, 12, 14, 6, 0, 0, tzinfo=timezone.utc)
    assert (
        build_report_slug("market_update_6h", coverage_end_at=h_end)
        == "market-update-6h-2026-12-14-0600utc"
    )

    w_end = datetime(2026, 12, 14, 8, 0, 0, tzinfo=timezone.utc)
    assert build_report_slug("weekly_review", coverage_end_at=w_end) == "weekly-review-2026-w51"

    rid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert (
        build_report_slug(
            "price_movement",
            coverage_end_at=h_end,
            subject_label="SOL/USDC",
            report_id=rid,
        )
        == "price-movement-sol-usdc-2026-12-14-12345678"
    )


def test_v2_scheduled_triggers_order_secondary_before_primary() -> None:
    now = datetime(2026, 12, 14, 8, 15, 0, tzinfo=timezone.utc)
    triggers = build_v2_scheduled_triggers(now=now)
    types = [t.report_type for t in triggers]

    last_secondary_idx = max(i for i, t in enumerate(types) if t in SECONDARY_REPORT_TYPES)
    first_primary_idx = min(i for i, t in enumerate(types) if t in PRIMARY_REPORT_TYPES)
    assert last_secondary_idx < first_primary_idx


def test_public_editorial_modules_never_reference_telegram_or_approvals() -> None:
    service_src = inspect.getsource(reporting_service)
    pipeline_src = inspect.getsource(pipeline_reporting)
    for forbidden in ("publish_report_to_telegram", "TelegramPublisher", "ReportApproval"):
        assert forbidden not in service_src
        assert forbidden not in pipeline_src


# ---------------------------------------------------------------------------
# PostgreSQL Integration Tests
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_migration_0012_publication_guard_legacy_backfill_and_relations_pg() -> None:
    settings = get_database_settings()
    engine = create_engine_from_url(settings.require_database_url())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip(f"PostgreSQL unavailable: {health.detail}")

    session_factory = create_session_factory(engine)
    created_report_ids: list[uuid.UUID] = []
    try:
        # 1. Legacy defaults keep historical/V1 reports internal, unpublished, legacy_unverified.
        async with session_factory() as session:
            legacy = AiReport(
                scope_type="market",
                title="Legacy V1 Internal Draft",
                report_json={"title": "Legacy"},
                model_name="gemini-3.8-flash-mock",
            )
            session.add(legacy)
            await session.flush()
            created_report_ids.append(legacy.id)
            assert legacy.report_type == "legacy_v1"
            assert legacy.visibility == "internal"
            assert legacy.publication_status == "unpublished"
            assert legacy.validation_status == "legacy_unverified"
            assert legacy.slug is None
            await session.commit()

        # 2. DB CHECK constraint rejects publication_status='published' when validation_status != 'passed'
        async with session_factory() as session:
            bad_pub = AiReport(
                scope_type="ecosystem",
                report_type="daily_brief",
                visibility="public",
                publication_status="published",
                validation_status="failed",
                slug=f"bad-pub-{uuid.uuid4().hex[:8]}",
                published_at=datetime.now(timezone.utc),
                title="Invalid Published Report",
                report_json={"title": "Invalid"},
                model_name="gemini-3.8-flash-mock",
            )
            session.add(bad_pub)
            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()

        # 3. DB CHECK constraint rejects publication_status='published' when visibility='internal'
        async with session_factory() as session:
            bad_vis = AiReport(
                scope_type="ecosystem",
                report_type="daily_brief",
                visibility="internal",
                publication_status="published",
                validation_status="passed",
                slug=f"bad-vis-{uuid.uuid4().hex[:8]}",
                published_at=datetime.now(timezone.utc),
                title="Invalid Internal Published Report",
                report_json={"title": "Invalid"},
                model_name="gemini-3.8-flash-mock",
            )
            session.add(bad_vis)
            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()

        # 4. report_relations CHECK constraints: self-reference, zero-target, mismatched type
        async with session_factory() as session:
            self_rel = ReportRelation(
                report_id=legacy.id,
                relation_type="synthesises_report",
                related_report_id=legacy.id,
            )
            session.add(self_rel)
            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()

        async with session_factory() as session:
            zero_rel = ReportRelation(
                report_id=legacy.id,
                relation_type="covers_asset",
            )
            session.add(zero_rel)
            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()

        async with session_factory() as session:
            other = AiReport(
                scope_type="ecosystem",
                report_type="volume_anomalies",
                visibility="public",
                publication_status="published",
                validation_status="passed",
                slug=f"rel-check-{uuid.uuid4().hex[:8]}",
                published_at=datetime.now(timezone.utc),
                title="Valid Secondary Report",
                report_json={"title": "Valid"},
                model_name="gemini-3.8-flash-mock",
            )
            session.add(other)
            await session.flush()
            created_report_ids.append(other.id)

            # Type mismatch: relation_type='covers_asset' but related_report_id set
            mismatch_rel = ReportRelation(
                report_id=legacy.id,
                relation_type="covers_asset",
                related_report_id=other.id,
            )
            session.add(mismatch_rel)
            with pytest.raises(IntegrityError):
                await session.flush()
            await session.rollback()
    finally:
        if created_report_ids:
            async with session_factory() as session:
                await session.execute(delete(AiReport).where(AiReport.id.in_(created_report_ids)))
                await session.commit()
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_v2_3_hierarchical_pipeline_synthesis_withholding_and_api_pg() -> None:
    settings = get_database_settings()
    engine = create_engine_from_url(settings.require_database_url())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip(f"PostgreSQL unavailable: {health.detail}")

    # Deterministic future timestamp inside a rolled-back savepoint transaction
    # so zero test rows persist and append-only report_evidence is never mutated/deleted.
    now = datetime(2031, 3, 15, 12, 0, 0, tzinfo=timezone.utc)
    run_suffix = uuid.uuid4().hex[:12]
    test_mint = f"V23Mint{run_suffix}1111111111111111111111"
    test_pool_addr = f"V23Pool{run_suffix}1111111111111111111111"

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            session_factory = async_sessionmaker(
                bind=conn,
                class_=AsyncSession,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )

            # 1. Seed controlled fresh observations (asset, pool, snapshots, events, news)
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
                    symbol="V23T",
                    name="V23 Test Token",
                    decimals=6,
                    is_active=True,
                    is_watchlist=True,
                    discovery_source="watchlist_seed",
                    discovered_at=now - timedelta(hours=2),
                )
                session.add(asset)
                await session.flush()

                pool = Pool(
                    pool_address=test_pool_addr,
                    dex_id=dex.id,
                    name="V23T / USDC",
                    discovery_source="geckoterminal_trending",
                    discovered_at=now - timedelta(hours=1),
                    monitoring_status="monitored",
                    monitoring_tier=1,
                    last_observed_at=now - timedelta(minutes=2),
                )
                session.add(pool)
                await session.flush()

                session.add(
                    TokenMarketSnapshot(
                        asset_id=asset.id,
                        observed_at=now - timedelta(minutes=2),
                        source="coingecko",
                        aggregated_price_usd=Decimal("12.34"),
                        aggregated_market_cap_usd=Decimal("123400000"),
                        aggregated_volume_24h_usd=Decimal("9876543.21"),
                        price_change_24h_pct=Decimal("18.45"),
                    )
                )
                session.add(
                    PoolSnapshot(
                        pool_id=pool.id,
                        observed_at=now - timedelta(minutes=2),
                        source="geckoterminal",
                        pool_base_price_usd=Decimal("12.36"),
                        pool_quote_price_usd=Decimal("1.00"),
                        pool_liquidity_usd=Decimal("450000.00"),
                        pool_volume_24h_usd=Decimal("1200000.00"),
                        pool_volume_1h_usd=Decimal("180000.00"),
                        buys_24h=320,
                        sells_24h=140,
                    )
                )

                ev_vol = IntelligenceEvent(
                    asset_id=asset.id,
                    pool_id=pool.id,
                    event_type="pool_volume_spike",
                    severity="warning",
                    title="V23T / USDC Volume Spike",
                    summary="Hourly pool volume exceeded baseline.",
                    metrics_json={"spike_ratio": "4.50", "current_volume_usd": "180000.00"},
                    dedupe_key=f"v23:vol:{uuid.uuid4()}",
                    detected_at=now - timedelta(minutes=5),
                    significance_score=Decimal("78.00"),
                    significance_tier="report_worthy",
                    rule_version="v2",
                )
                ev_price = IntelligenceEvent(
                    asset_id=asset.id,
                    pool_id=pool.id,
                    event_type="aggregated_price_movement",
                    severity="critical",
                    title="V23T Significant Price Surge",
                    summary="Price moved +18.45% in 24h.",
                    metrics_json={"price_change_24h_pct": "18.45"},
                    dedupe_key=f"v23:price:{uuid.uuid4()}",
                    detected_at=now - timedelta(minutes=4),
                    significance_score=Decimal("88.00"),
                    significance_tier="report_worthy",
                    rule_version="v2",
                )
                session.add_all([ev_vol, ev_price])
                await session.flush()

                news = NewsItem(
                    url=f"https://example.com/v23-news-{uuid.uuid4().hex[:8]}",
                    title="Solana Ecosystem V23 Integration Milestone",
                    source_name="ExampleWire",
                    related_coin_ids=["solana"],
                    published_at=now - timedelta(minutes=10),
                    source="coingecko_news",
                )
                session.add(news)
                await session.commit()

            # 2. Run V2 hierarchical stage:
            #    - volume_anomalies (passes & auto-publishes)
            #    - liquidity_watch (bad numeric -> withheld, must NOT block daily_brief!)
            #    - daily_brief (synthesises volume_anomalies + events + news, auto-publishes)
            #    - price_movement (event-triggered from ev_price, auto-publishes)
            mock_gemini = _MockV2GeminiClient(bad_numeric_for_types={"liquidity_watch"})
            policy = V2HierarchicalReportingPolicy(
                enabled=True,
                max_per_cycle=6,
                max_per_day=50,
                min_evidence_items=1,
            )
            planned = build_v2_scheduled_triggers(
                now=now,
                report_types=("volume_anomalies", "liquidity_watch", "daily_brief"),
            )
            created_trigger_keys = [
                *(t.trigger_key for t in planned),
                f"pub:price_movement:event:{ev_price.id}",
            ]

            summary = await run_v2_hierarchical_report_stage(
                session_factory,
                gemini_client=mock_gemini,
                created_event_ids=[ev_price.id],
                policy=policy,
                report_types=("volume_anomalies", "liquidity_watch", "daily_brief"),
                now_fn=lambda: now,
            )

            # price_movement + volume_anomalies + daily_brief published (3); liquidity_watch withheld (1)
            assert summary.reports_published == 3
            assert summary.reports_withheld == 1
            assert summary.attempts_made == 4
            assert len(summary.published_slugs) == 3
            assert len(summary.llm_usage) == 4

            # Inspect persisted reports
            async with session_factory() as session:
                reports = list(
                    (
                        await session.execute(
                            select(AiReport).where(AiReport.trigger_key.in_(created_trigger_keys))
                        )
                    )
                    .scalars()
                    .all()
                )
                created_report_ids = [r.id for r in reports]
                by_type = {r.report_type: r for r in reports}

                assert set(by_type.keys()) == {
                    "price_movement",
                    "volume_anomalies",
                    "liquidity_watch",
                    "daily_brief",
                }

                # Withheld report check
                liq_rep = by_type["liquidity_watch"]
                assert liq_rep.publication_status == "withheld"
                assert liq_rep.validation_status == "failed"
                assert liq_rep.slug is None
                assert liq_rep.published_at is None
                assert len(liq_rep.validation_errors_json) >= 1
                assert "llm_usage" in liq_rep.report_json

                # Published Daily Brief check + secondary report synthesis
                daily = by_type["daily_brief"]
                vol = by_type["volume_anomalies"]
                assert daily.publication_status == "published"
                assert daily.validation_status == "passed"
                assert daily.visibility == "public"
                assert daily.slug is not None
                assert daily.published_at is not None
                assert daily.coverage_start_at is not None
                assert daily.coverage_end_at is not None
                assert "llm_usage" in daily.report_json

                # Daily Brief MUST synthesise the published volume_anomalies report (and NOT withheld liquidity_watch)
                daily_rels = list(
                    (
                        await session.execute(
                            select(ReportRelation).where(ReportRelation.report_id == daily.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                synth_ids = {
                    r.related_report_id
                    for r in daily_rels
                    if r.relation_type == "synthesises_report"
                }
                assert vol.id in synth_ids
                assert liq_rep.id not in synth_ids

                daily_ev = list(
                    (
                        await session.execute(
                            select(ReportEvidence).where(
                                ReportEvidence.report_id == daily.id,
                                ReportEvidence.evidence_type == "ai_report",
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert any(e.record_id == str(vol.id) for e in daily_ev)

                # ZERO human approval rows and ZERO Telegram publication rows
                approvals_cnt = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(ReportApproval)
                            .where(ReportApproval.report_id.in_(created_report_ids))
                        )
                    ).scalar_one()
                )
                pubs_cnt = int(
                    (
                        await session.execute(
                            select(func.count())
                            .select_from(ReportPublication)
                            .where(ReportPublication.report_id.in_(created_report_ids))
                        )
                    ).scalar_one()
                )
                assert approvals_cnt == 0
                assert pubs_cnt == 0

            # 3. Idempotency: second run in same window triggers 0 new Gemini calls
            calls_before = len(mock_gemini.calls)
            summary2 = await run_v2_hierarchical_report_stage(
                session_factory,
                gemini_client=mock_gemini,
                created_event_ids=[ev_price.id],
                policy=policy,
                report_types=("volume_anomalies", "liquidity_watch", "daily_brief"),
                now_fn=lambda: now,
            )
            assert summary2.attempts_made == 0
            assert len(mock_gemini.calls) == calls_before
            skipped_map = dict(summary2.skipped_by_reason)
            deferred_map = dict(summary2.deferred_by_reason)
            assert skipped_map.get("already_generated", 0) == 3
            assert deferred_map.get("retry_backoff_active", 0) == 1

            # 4. API verification: public_only excludes withheld, slug & UUID lookup both work, relations returned
            app = create_app(settings=settings)
            app.state.engine = engine
            app.state.session_factory = session_factory
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                resp_list = await client.get(
                    "/api/v1/reports",
                    params={"public_only": "true", "report_type": "daily_brief"},
                )
                assert resp_list.status_code == 200
                items = resp_list.json()["items"]
                assert any(item["slug"] == daily.slug for item in items)
                assert all(item["publication_status"] == "published" for item in items)

                # Withheld report must never appear in public_only
                resp_liq = await client.get(
                    "/api/v1/reports",
                    params={"public_only": "true", "report_type": "liquidity_watch"},
                )
                assert resp_liq.status_code == 200
                assert not any(item["id"] == str(liq_rep.id) for item in resp_liq.json()["items"])

                # Filter by mint returns ecosystem reports covering the asset via report_relations
                resp_mint = await client.get(
                    "/api/v1/reports",
                    params={"public_only": "true", "mint": test_mint},
                )
                assert resp_mint.status_code == 200
                assert any(item["slug"] == daily.slug for item in resp_mint.json()["items"])

                # Permanent slug lookup
                resp_slug = await client.get(f"/api/v1/reports/{daily.slug}")
                assert resp_slug.status_code == 200
                detail_slug = resp_slug.json()
                assert detail_slug["id"] == str(daily.id)
                assert detail_slug["slug"] == daily.slug
                assert any(
                    rel["relation_type"] == "synthesises_report"
                    and rel["related_report_slug"] == vol.slug
                    for rel in detail_slug["relations"]
                )

                # Backward-compatible UUID lookup
                resp_uuid = await client.get(f"/api/v1/reports/{daily.id}")
                assert resp_uuid.status_code == 200
                assert resp_uuid.json()["slug"] == daily.slug

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_primary_synthesis_excludes_non_published_and_discloses_missing_categories_pg() -> None:
    """Verify Daily Brief only synthesises published+passed public reports and discloses missing categories."""
    from backend.reporting.evidence_selector import select_v2_evidence_package
    from backend.reporting.service import generate_and_persist_report

    settings = get_database_settings()
    engine = create_engine_from_url(settings.require_database_url())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip(f"PostgreSQL unavailable: {health.detail}")

    now = datetime(2032, 4, 20, 12, 0, 0, tzinfo=timezone.utc)
    run_suffix = uuid.uuid4().hex[:10]
    test_mint = f"V23ResMint{run_suffix}111111111111111111"
    test_pool_addr = f"V23ResPool{run_suffix}111111111111111111"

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
                    symbol="RES23",
                    name="Resilience Test Token",
                    decimals=6,
                    is_active=True,
                    is_watchlist=True,
                    discovery_source="watchlist_seed",
                    discovered_at=now - timedelta(hours=2),
                )
                session.add(asset)
                await session.flush()

                pool = Pool(
                    pool_address=test_pool_addr,
                    dex_id=dex.id,
                    name="RES23 / USDC",
                    discovery_source="geckoterminal_trending",
                    discovered_at=now - timedelta(hours=1),
                    monitoring_status="monitored",
                    monitoring_tier=1,
                    last_observed_at=now - timedelta(minutes=2),
                )
                session.add(pool)
                await session.flush()

                session.add(
                    TokenMarketSnapshot(
                        asset_id=asset.id,
                        observed_at=now - timedelta(minutes=2),
                        source="coingecko",
                        aggregated_price_usd=Decimal("4.50"),
                        aggregated_market_cap_usd=Decimal("45000000"),
                        aggregated_volume_24h_usd=Decimal("2500000"),
                        price_change_24h_pct=Decimal("6.25"),
                    )
                )
                session.add(
                    PoolSnapshot(
                        pool_id=pool.id,
                        observed_at=now - timedelta(minutes=2),
                        source="geckoterminal",
                        pool_base_price_usd=Decimal("4.51"),
                        pool_quote_price_usd=Decimal("1.00"),
                        pool_liquidity_usd=Decimal("300000.00"),
                        pool_volume_24h_usd=Decimal("800000.00"),
                        pool_volume_1h_usd=Decimal("90000.00"),
                        buys_24h=150,
                        sells_24h=100,
                    )
                )

                # Seed 1 valid published public secondary report + 4 non-eligible reports in the window:
                #   1. published public volume_anomalies -> MUST be synthesised
                #   2. withheld/failed public liquidity_watch -> MUST be excluded
                #   3. internal unpublished market_movers -> MUST be excluded
                #   4. private unpublished emerging_tokens -> MUST be excluded
                #   5. legacy_v1 internal draft -> MUST be excluded
                pub_vol = AiReport(
                    scope_type="ecosystem",
                    report_type="volume_anomalies",
                    visibility="public",
                    publication_status="published",
                    validation_status="passed",
                    slug=f"volume-anomalies-res-{run_suffix}",
                    published_at=now - timedelta(hours=1),
                    coverage_start_at=now - timedelta(hours=5),
                    coverage_end_at=now - timedelta(hours=1),
                    title="Published Volume Anomalies",
                    report_json={"executive_summary": "Verified volume spike."},
                    model_name="gemini-3.8-flash-mock",
                )
                withheld_liq = AiReport(
                    scope_type="ecosystem",
                    report_type="liquidity_watch",
                    visibility="public",
                    publication_status="withheld",
                    validation_status="failed",
                    slug=None,
                    published_at=None,
                    coverage_start_at=now - timedelta(hours=6),
                    coverage_end_at=now - timedelta(hours=1),
                    validation_errors_json=["NumericClaim mismatch"],
                    title="Withheld Liquidity Watch",
                    report_json={"executive_summary": "Should never be synthesised."},
                    model_name="gemini-3.8-flash-mock",
                )
                internal_movers = AiReport(
                    scope_type="ecosystem",
                    report_type="market_movers",
                    visibility="internal",
                    publication_status="unpublished",
                    validation_status="passed",
                    slug=None,
                    published_at=None,
                    coverage_start_at=now - timedelta(hours=6),
                    coverage_end_at=now - timedelta(hours=1),
                    title="Internal Market Movers Draft",
                    report_json={"executive_summary": "Internal draft only."},
                    model_name="gemini-3.8-flash-mock",
                )
                from backend.repositories.users import create_user
                from backend.tests.auth_helpers import generate_test_solana_keypair

                _, priv_wallet = generate_test_solana_keypair()
                priv_owner = await create_user(
                    session, wallet_address=priv_wallet, role="subscriber"
                )
                private_emerging = AiReport(
                    scope_type="ecosystem",
                    report_type="emerging_tokens",
                    visibility="private",
                    owner_user_id=priv_owner.id,
                    publication_status="unpublished",
                    validation_status="passed",
                    slug=None,
                    published_at=None,
                    coverage_start_at=now - timedelta(hours=24),
                    coverage_end_at=now - timedelta(hours=1),
                    title="Private Subscriber Emerging Tokens",
                    report_json={"executive_summary": "Private report."},
                    model_name="gemini-3.8-flash-mock",
                )
                legacy_draft = AiReport(
                    scope_type="market",
                    report_type="legacy_v1",
                    visibility="internal",
                    publication_status="unpublished",
                    validation_status="legacy_unverified",
                    title="Legacy V1 Draft",
                    report_json={"executive_summary": "Legacy unverified."},
                    model_name="gemini-3.8-flash-mock",
                )
                session.add_all([pub_vol, withheld_liq, internal_movers, private_emerging, legacy_draft])
                await session.commit()

            # 1. Inspect Daily Brief evidence package: only pub_vol is synthesised; missing categories disclosed.
            async with session_factory() as session:
                pkg = await select_v2_evidence_package(
                    session,
                    report_type="daily_brief",
                    as_of=now,
                )

            ai_report_items = [it for it in pkg.items if it.evidence_type == "ai_report"]
            assert [it.record_id for it in ai_report_items] == [str(pub_vol.id)]

            synth_rel_ids = {
                r.related_report_id
                for r in pkg.relations
                if r.relation_type == "synthesises_report"
            }
            assert synth_rel_ids == {pub_vol.id}
            assert withheld_liq.id not in synth_rel_ids
            assert internal_movers.id not in synth_rel_ids
            assert private_emerging.id not in synth_rel_ids
            assert legacy_draft.id not in synth_rel_ids

            partial_gap = next(
                (g for g in pkg.data_gaps if "Partial secondary synthesis" in g),
                None,
            )
            assert partial_gap is not None
            for missing_cat in ("liquidity_watch", "market_movers", "emerging_tokens"):
                assert missing_cat in partial_gap
            assert "volume_anomalies" not in partial_gap

            # 2. Persist Daily Brief via generate_and_persist_report and verify limitations carry the disclosure.
            res = await generate_and_persist_report(
                session_factory,
                scope="ecosystem",
                gemini_client=_MockV2GeminiClient(),
                as_of=now,
                preselected_package=pkg,
                report_type="daily_brief",
                visibility="public",
                persist_withheld_on_validation_failure=True,
            )
            assert res.publication_status == "published"
            async with session_factory() as session:
                persisted = await session.get(AiReport, res.report_id)
                assert persisted is not None
                lims = persisted.report_json.get("limitations", [])
                assert any("Partial secondary synthesis" in lim for lim in lims)

            await trans.rollback()
    finally:
        await engine.dispose()
