"""Offline and PostgreSQL integration tests for Phase 5.2 automated report generation.

All Gemini calls are mocked — zero real Gemini API requests or Telegram messages.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url, create_session_factory
from backend.ingestion.context import IngestionContext
from backend.ingestion.monitoring import OperationalStatusReport, TableFreshnessRow
from backend.ingestion.watchlist import load_watchlist
from backend.intelligence.types import IntelligenceRunSummary
from backend.models.intelligence import (
    AiReport,
    IntelligenceEvent,
    ReportApproval,
    ReportEvidence,
    ReportPublication,
)
from backend.models.provenance import PipelineRun, ReportTriggerClaim
from backend.models.registry import Asset, Pool
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot
from backend.pipeline import (
    ReportAutomationPolicy,
    ReportTriggerCandidate,
    build_scheduled_triggers,
    claim_report_trigger,
    compute_pipeline_status,
    evaluate_evidence_for_automation,
    recover_stale_running_runs,
    run_automated_report_stage,
    run_pipeline_once,
)
from backend.reporting.gemini_client import PROMPT_VERSION
from backend.reporting.schemas import (
    EvidenceItem,
    EvidencePackage,
    GeneratedReportContent,
    ReportGenerationError,
)
from backend.reporting.service import generate_and_persist_report

SOL_MINT = "So11111111111111111111111111111111111111112"
SOL_USDC_POOL = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"
T_DAY = datetime(2030, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
TEST_LOCK_KEY = 0x534D4950_00059998


class _MockGeminiClient:
    model_name = "gemini-3.8-flash-mock"
    prompt_version = PROMPT_VERSION

    def __init__(self, *, fail: bool = False, bad_numeric: bool = False) -> None:
        self.fail = fail
        self.bad_numeric = bad_numeric
        self.calls: list[str] = []

    async def generate_report(self, package: EvidencePackage) -> GeneratedReportContent:
        self.calls.append(f"{package.scope}:{package.subject_label}")
        if self.fail:
            raise ReportGenerationError("Simulated Gemini 503 outage")

        first = package.items[0]
        # Find a USD or numeric field on first evidence item if present, else use interpretation-only
        claims = []
        statement = f"Observed evidence {first.evidence_id} from {first.source}."
        classification = "interpretation"
        if "aggregated_price_usd" in first.snapshot:
            val = "999999.99" if self.bad_numeric else str(first.snapshot["aggregated_price_usd"])
            statement = f"Aggregated market price was observed at ${val}."
            classification = "fact"
            claims = [
                {
                    "metric": "price",
                    "value": val,
                    "unit": "usd",
                    "evidence_id": first.evidence_id,
                    "evidence_field": "aggregated_price_usd",
                }
            ]
        elif "pool_liquidity_usd" in first.snapshot:
            val = "999999999.99" if self.bad_numeric else str(first.snapshot["pool_liquidity_usd"])
            statement = f"Pool liquidity was observed at ${val}."
            classification = "fact"
            claims = [
                {
                    "metric": "liquidity",
                    "value": val,
                    "unit": "usd",
                    "evidence_id": first.evidence_id,
                    "evidence_field": "pool_liquidity_usd",
                }
            ]

        return GeneratedReportContent.model_validate(
            {
                "title": f"Automated {package.scope.title()} Draft Report",
                "scope": package.scope,
                "report_freshness": package.report_freshness,
                "generated_at": (package.as_of + timedelta(minutes=1)).isoformat(),
                "as_of": package.as_of.isoformat(),
                "executive_summary": f"Validated evidence summary for {package.subject_label}.",
                "market_conditions": "Persisted observations evaluated deterministically.",
                "key_observations": [
                    {
                        "statement": statement,
                        "classification": classification,
                        "evidence_ids": [first.evidence_id],
                        "numeric_claims": claims,
                    }
                ],
                "positive_developments": [],
                "risk_factors": [],
                "intelligence_events": [],
                "limitations": list(package.data_gaps) or ["Automated draft awaiting human review."],
                "confidence": "low",
                "evidence_references": [first.evidence_id],
            }
        )


# ---------------------------------------------------------------------------
# Offline unit tests: triggers, evidence gates, pipeline status
# ---------------------------------------------------------------------------


def test_build_scheduled_triggers_uses_utc_date_and_verified_sol_mint() -> None:
    watchlist = load_watchlist()
    triggers = build_scheduled_triggers(now=T_DAY, watchlist=watchlist)
    assert [t.trigger_key for t in triggers] == [
        "scheduled:market:2030-06-15",
        "scheduled:asset:SOL:2030-06-15",
    ]
    assert triggers[0].scope == "market"
    assert triggers[1].scope == "asset"
    assert triggers[1].mint_address == SOL_MINT


def test_evidence_gates_reject_insufficient_and_historical_stale_without_gemini() -> None:
    item = EvidenceItem(
        evidence_id="EV-001",
        evidence_type="token_market_snapshot",
        source="coingecko",
        record_id="1",
        observed_at=T_DAY,
        ingested_at=T_DAY,
        ingestion_run_id=None,
        raw_api_response_id=1,
        source_url=None,
        snapshot={"aggregated_price_usd": "62.42"},
    )
    too_few = EvidencePackage(
        scope="market",
        as_of=T_DAY,
        subject_label="Solana Market",
        asset_id=None,
        pool_id=None,
        items=(item,),
        data_gaps=(),
        report_freshness="current",
        latest_evidence_at=T_DAY,
        earliest_evidence_at=T_DAY,
    )
    ok, reason = evaluate_evidence_for_automation(too_few, min_evidence_items=2)
    assert not ok and reason == "insufficient_evidence"

    stale = EvidencePackage(
        scope="market",
        as_of=T_DAY,
        subject_label="Solana Market",
        asset_id=None,
        pool_id=None,
        items=(item, item),
        data_gaps=("Data is stale.",),
        report_freshness="historical_stale",
        latest_evidence_at=T_DAY,
        earliest_evidence_at=T_DAY,
    )
    ok, reason = evaluate_evidence_for_automation(stale, min_evidence_items=2)
    assert not ok and reason == "historical_stale_evidence"

    fresh = EvidencePackage(
        scope="market",
        as_of=T_DAY,
        subject_label="Solana Market",
        asset_id=None,
        pool_id=None,
        items=(item, item),
        data_gaps=(),
        report_freshness="current",
        latest_evidence_at=T_DAY,
        earliest_evidence_at=T_DAY,
    )
    ok, reason = evaluate_evidence_for_automation(fresh, min_evidence_items=2)
    assert ok and reason == "eligible"

    # Reporting failure results in partial status rather than complete success
    assert compute_pipeline_status(job_summaries=[], detection_status="skipped", reporting_failures=1) == "partial"


# ---------------------------------------------------------------------------
# PostgreSQL integration tests (rolled back via savepoint + 2-conn concurrency)
# ---------------------------------------------------------------------------


async def _require_live_engine():
    settings = get_database_settings()
    engine = create_engine_from_url(settings.database_url.get_secret_value())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip("Local PostgreSQL is not reachable")
    return engine


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_automated_reporting_triggers_idempotency_cooldown_retries_and_limits() -> None:
    """Comprehensive PostgreSQL verification of Phase 5.2 inside a rolled-back transaction."""
    engine = await _require_live_engine()
    watchlist = load_watchlist()

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            scoped_factory = async_sessionmaker(
                bind=conn,
                class_=AsyncSession,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )

            # Seed isolated fresh snapshots at deterministic future date T_DAY inside the
            # rolled-back savepoint so trigger keys (scheduled:*:2030-06-15) and daily limits
            # never collide with real live-database pipeline records for today.
            fresh_now = T_DAY

            async with scoped_factory() as session:
                sol_asset = (
                    await session.execute(select(Asset).where(Asset.mint_address == SOL_MINT).limit(1))
                ).scalar_one_or_none()
                assert sol_asset is not None, "Watchlist SOL asset must exist in PostgreSQL"
                sol_pool = (
                    await session.execute(select(Pool).where(Pool.pool_address == SOL_USDC_POOL).limit(1))
                ).scalar_one_or_none()
                assert sol_pool is not None, "Watchlist SOL/USDC pool must exist in PostgreSQL"

                session.add(
                    TokenMarketSnapshot(
                        asset_id=sol_asset.id,
                        observed_at=fresh_now,
                        source="coingecko",
                        aggregated_price_usd="150.25",
                        aggregated_market_cap_usd="70000000000",
                        aggregated_volume_24h_usd="2500000000",
                        price_change_24h_pct="2.50",
                    )
                )
                session.add(
                    PoolSnapshot(
                        pool_id=sol_pool.id,
                        observed_at=fresh_now,
                        source="geckoterminal",
                        pool_base_price_usd="150.30",
                        pool_quote_price_usd="1.00",
                        pool_liquidity_usd="12500000.00",
                        pool_volume_24h_usd="45000000.00",
                        pool_volume_1h_usd="2000000.00",
                        buys_24h=1200,
                        sells_24h=1100,
                    )
                )

                # Seed 4 events: 1 historical critical (NOT in created_event_ids),
                # 1 newly created warning, 1 newly created info, and 2 newly created critical
                hist_crit = IntelligenceEvent(
                    event_type="liquidity_shift",
                    severity="critical",
                    title="Historical critical event",
                    summary="Already existed before this run.",
                    metrics_json={},
                    dedupe_key=f"hist_crit_{uuid.uuid4().hex}",
                    detected_at=fresh_now - timedelta(hours=10),
                )
                new_warn = IntelligenceEvent(
                    event_type="liquidity_shift",
                    severity="warning",
                    title="New warning event",
                    summary="Warning should not trigger report.",
                    metrics_json={},
                    dedupe_key=f"new_warn_{uuid.uuid4().hex}",
                    detected_at=fresh_now,
                )
                new_info = IntelligenceEvent(
                    event_type="anomalous_trade",
                    severity="info",
                    title="New info event",
                    summary="Info should not trigger report.",
                    metrics_json={},
                    dedupe_key=f"new_info_{uuid.uuid4().hex}",
                    detected_at=fresh_now,
                )
                new_crit_1 = IntelligenceEvent(
                    event_type="price_dislocation",
                    severity="critical",
                    title="Critical event 1",
                    summary="Critical event triggering report.",
                    metrics_json={},
                    dedupe_key=f"new_crit1_{uuid.uuid4().hex}",
                    detected_at=fresh_now,
                )
                new_crit_2 = IntelligenceEvent(
                    event_type="price_dislocation",
                    severity="critical",
                    title="Critical event 2 (same scope -> cooldown)",
                    summary="Second critical event within 4h cooldown.",
                    metrics_json={},
                    dedupe_key=f"new_crit2_{uuid.uuid4().hex}",
                    detected_at=fresh_now + timedelta(seconds=1),
                )
                session.add_all([hist_crit, new_warn, new_info, new_crit_1, new_crit_2])
                await session.commit()

            # 1. Stale evidence skips without calling Gemini
            stale_mock = _MockGeminiClient()
            stale_summary = await run_automated_report_stage(
                scoped_factory,
                watchlist=watchlist,
                gemini_client=stale_mock,
                created_event_ids=(),
                now_fn=lambda: fresh_now + timedelta(hours=24),
            )
            assert stale_summary.reports_generated == 0
            assert len(stale_mock.calls) == 0
            assert dict(stale_summary.skipped_by_reason).get("historical_stale_evidence", 0) >= 1

            # 2. Fresh run with new warning + info + 2 critical events:
            #    - hist_crit is NOT in created_event_ids -> ignored
            #    - new_warn and new_info -> ignored (only critical eligible)
            #    - new_crit_1 -> generates draft #1
            #    - new_crit_2 -> deferred by 4h event_cooldown_active!
            #    - scheduled:market -> NOT blocked by event cooldown -> generates draft #2 (hits per_cycle=2!)
            #    - scheduled:asset:SOL -> deferred by per_cycle_limit_reached!
            mock_ok = _MockGeminiClient()
            policy = ReportAutomationPolicy(max_per_cycle=2, max_per_day=6, event_cooldown_hours=4)
            run1 = await run_automated_report_stage(
                scoped_factory,
                watchlist=watchlist,
                gemini_client=mock_ok,
                created_event_ids=(new_warn.id, new_info.id, new_crit_1.id, new_crit_2.id),
                policy=policy,
                now_fn=lambda: fresh_now,
            )
            assert run1.reports_generated == 2
            assert run1.attempts_made == 2
            assert dict(run1.deferred_by_reason).get("event_cooldown_active") == 1
            assert dict(run1.deferred_by_reason).get("per_cycle_limit_reached") == 1

            # Verify all generated reports are strictly `draft` with 0 approvals and 0 publications
            async with scoped_factory() as session:
                for rid in run1.generated_report_ids:
                    rep = await session.get(AiReport, rid)
                    assert rep is not None and rep.status == "draft"
                    assert rep.trigger_key is not None
                    assert (await session.scalar(select(func.count()).select_from(ReportEvidence).where(ReportEvidence.report_id == rid))) > 0
                    assert (await session.scalar(select(func.count()).select_from(ReportApproval).where(ReportApproval.report_id == rid))) == 0
                    assert (await session.scalar(select(func.count()).select_from(ReportPublication).where(ReportPublication.report_id == rid))) == 0

            # 3. Second cycle right after:
            #    - new_crit_1 & scheduled:market already generated (idempotent skip!)
            #    - scheduled:asset:SOL now generates draft #3!
            mock_ok2 = _MockGeminiClient()
            run2 = await run_automated_report_stage(
                scoped_factory,
                watchlist=watchlist,
                gemini_client=mock_ok2,
                created_event_ids=(new_crit_1.id,),
                policy=policy,
                now_fn=lambda: fresh_now,
            )
            assert run2.reports_generated == 1
            assert dict(run2.skipped_by_reason).get("already_generated") == 2

            # 4. Third cycle on same day: everything already generated -> 0 Gemini calls!
            mock_ok3 = _MockGeminiClient()
            run3 = await run_automated_report_stage(
                scoped_factory,
                watchlist=watchlist,
                gemini_client=mock_ok3,
                created_event_ids=(),
                policy=policy,
                now_fn=lambda: fresh_now,
            )
            assert run3.reports_generated == 0
            assert len(mock_ok3.calls) == 0

            # 5. Gemini failure + numeric validation rejection + retry backoff semantics
            async with scoped_factory() as session:
                fail_ev = IntelligenceEvent(
                    event_type="liquidity_shift",
                    severity="critical",
                    title="Event for failure & retry test",
                    summary="Tests failure backoff and retry.",
                    metrics_json={},
                    dedupe_key=f"fail_ev_{uuid.uuid4().hex}",
                    detected_at=fresh_now,
                )
                session.add(fail_ev)
                await session.commit()

            # Attempt 1 fails with bad numeric claim (proves numeric validation remains enforced!)
            bad_num_mock = _MockGeminiClient(bad_numeric=True)
            fail_run = await run_automated_report_stage(
                scoped_factory,
                watchlist=watchlist,
                gemini_client=bad_num_mock,
                created_event_ids=(fail_ev.id,),
                policy=ReportAutomationPolicy(
                    max_per_cycle=2,
                    max_per_day=6,
                    event_cooldown_hours=0,
                    max_attempts=2,
                    retry_backoff_minutes=60,
                ),
                now_fn=lambda: fresh_now,
            )
            assert fail_run.reports_generated == 0
            assert len(fail_run.failures) == 1

            # Immediate next cycle (10m later) -> deferred by retry_backoff_active (0 Gemini calls!)
            backoff_mock = _MockGeminiClient()
            backoff_run = await run_automated_report_stage(
                scoped_factory,
                watchlist=watchlist,
                gemini_client=backoff_mock,
                created_event_ids=(fail_ev.id,),
                policy=ReportAutomationPolicy(
                    max_per_cycle=2,
                    max_per_day=6,
                    event_cooldown_hours=0,
                    max_attempts=2,
                    retry_backoff_minutes=60,
                ),
                now_fn=lambda: fresh_now + timedelta(minutes=10),
            )
            assert backoff_run.attempts_made == 0
            assert dict(backoff_run.deferred_by_reason).get("retry_backoff_active") == 1

            # 6. Manual report generation remains backward-compatible (trigger_key=NULL)
            manual_res = await generate_and_persist_report(
                scoped_factory,
                scope="market",
                gemini_client=_MockGeminiClient(),
                as_of=fresh_now,
            )
            assert manual_res.status == "draft"
            async with scoped_factory() as session:
                manual_row = await session.get(AiReport, manual_res.report_id)
                assert manual_row is not None and manual_row.trigger_key is None

            # 7. Abandoned claim recovery after crashed pipeline run
            async with scoped_factory() as session:
                orphan_pipe = PipelineRun(
                    pipeline_name="test_claim_recovery",
                    status="running",
                    started_at=fresh_now - timedelta(minutes=20),
                )
                session.add(orphan_pipe)
                await session.flush()
                abandoned_claim = ReportTriggerClaim(
                    trigger_key=f"event:{uuid.uuid4()}",
                    trigger_type="critical_event",
                    scope_type="market",
                    scope_identifier="market",
                    pipeline_run_id=orphan_pipe.id,
                    status="claimed",
                    attempts=1,
                    max_attempts=2,
                    claimed_at=fresh_now - timedelta(minutes=20),
                    last_attempt_at=fresh_now - timedelta(minutes=20),
                )
                session.add(abandoned_claim)
                await session.commit()
                claim_id = abandoned_claim.id

                rec_pipe, _ = await recover_stale_running_runs(
                    session,
                    pipeline_name="test_claim_recovery",
                    now=fresh_now,
                )
                await session.commit()
                assert rec_pipe == 1

            async with scoped_factory() as verify_session:
                refreshed_claim = await verify_session.get(ReportTriggerClaim, claim_id)
                assert refreshed_claim is not None
                assert refreshed_claim.status == "failed"
                assert refreshed_claim.next_retry_after == fresh_now

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_concurrent_report_claims_enforce_uniqueness_and_daily_limit() -> None:
    """Two concurrent PostgreSQL sessions cannot claim the same trigger OR exceed max_per_day."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    tag = uuid.uuid4().hex[:8]
    same_key = f"event:concurrent_{tag}"
    key_a = f"event:daily_a_{tag}"
    key_b = f"event:daily_b_{tag}"
    created_keys = [same_key, key_a, key_b]

    try:
        # 1. Two concurrent sessions race for the exact same trigger_key -> exactly ONE claimed
        cand_same = ReportTriggerCandidate(
            trigger_key=same_key,
            trigger_type="critical_event",
            scope="market",
            scope_identifier=f"market_{tag}",
        )
        policy_open = ReportAutomationPolicy(max_per_day=50, event_cooldown_hours=0)

        async def _try_claim(cand: ReportTriggerCandidate, pol: ReportAutomationPolicy):
            async with session_factory() as s:
                dec = await claim_report_trigger(
                    s, cand, pipeline_run_id=None, policy=pol, now_utc=T_DAY
                )
                await s.commit()
                return dec

        d1, d2 = await asyncio.gather(
            _try_claim(cand_same, policy_open),
            _try_claim(cand_same, policy_open),
        )
        assert sorted([d1.outcome, d2.outcome]) == ["claimed", "skipped"]

        # 2. Two concurrent sessions race with max_per_day=2 (1 already used above) -> only ONE can claim!
        cand_a = ReportTriggerCandidate(
            trigger_key=key_a,
            trigger_type="critical_event",
            scope="market",
            scope_identifier=f"scope_a_{tag}",
        )
        cand_b = ReportTriggerCandidate(
            trigger_key=key_b,
            trigger_type="critical_event",
            scope="market",
            scope_identifier=f"scope_b_{tag}",
        )
        policy_cap2 = ReportAutomationPolicy(max_per_day=2, event_cooldown_hours=0)
        da, db = await asyncio.gather(
            _try_claim(cand_a, policy_cap2),
            _try_claim(cand_b, policy_cap2),
        )
        assert sorted([da.outcome, db.outcome]) == ["claimed", "deferred"]
    finally:
        async with session_factory() as cleanup:
            await cleanup.execute(
                delete(ReportTriggerClaim).where(ReportTriggerClaim.trigger_key.in_(created_keys))
            )
            await cleanup.commit()
        await engine.dispose()
