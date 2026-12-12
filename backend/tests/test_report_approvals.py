"""Offline and PostgreSQL integration tests for Step 3.3 human approval workflow."""

import asyncio
from datetime import datetime, timedelta, timezone
import uuid
import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.api.deps import require_admin_session
from backend.api.schemas import ReportApproveRequest, ReportReviewFeedbackRequest
from backend.auth.service import AdminSessionContext
from backend.config import get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url, create_session_factory
from backend.main import create_app
from backend.models.auth import AdminAuthChallenge, AdminAuthSession
from backend.models.intelligence import AiReport, ReportApproval, ReportEvidence, ReportPublication
from backend.repositories import reports as reports_repo
from backend.tests.auth_helpers import authenticate_admin_client, build_test_admin_settings

T0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


def test_review_transition_matrix_constants() -> None:
    assert reports_repo.SUBMIT_FOR_REVIEW_ALLOWED_FROM == frozenset({"draft"})
    assert reports_repo.REVIEW_DECISION_ALLOWED_FROM == frozenset({"in_review"})
    assert reports_repo.REVIEW_DECISION_TARGET_STATUS == {
        "approved": "approved",
        "changes_requested": "draft",
        "rejected": "rejected",
    }


def test_review_request_schema_validation() -> None:
    ok_approve = ReportApproveRequest(reviewer="  analyst_local  ", notes="  Looks solid  ")
    assert ok_approve.reviewer == "analyst_local"
    assert ok_approve.notes == "Looks solid"

    ok_approve_no_notes = ReportApproveRequest(reviewer="analyst_local", notes="   ")
    assert ok_approve_no_notes.notes is None

    with pytest.raises(ValidationError):
        ReportApproveRequest(reviewer="   ")

    ok_feedback = ReportReviewFeedbackRequest(reviewer="lead_reviewer", notes="Clarify stale pool timestamp.")
    assert ok_feedback.reviewer == "lead_reviewer"
    assert ok_feedback.notes == "Clarify stale pool timestamp."

    with pytest.raises(ValidationError):
        ReportReviewFeedbackRequest(reviewer="lead_reviewer", notes="   ")

    with pytest.raises(ValidationError):
        ReportReviewFeedbackRequest(reviewer="", notes="Missing reviewer")


def test_approval_routes_registered_in_openapi() -> None:
    app = create_app()
    paths = app.openapi()["paths"]

    assert set(paths["/api/v1/reports"].keys()) == {"get"}
    assert set(paths["/api/v1/reports/{report_id}"].keys()) == {"get"}
    assert set(paths["/api/v1/reports/{report_id}/submit-for-review"].keys()) == {"post"}
    assert set(paths["/api/v1/reports/{report_id}/approve"].keys()) == {"post"}
    assert set(paths["/api/v1/reports/{report_id}/request-changes"].keys()) == {"post"}
    assert set(paths["/api/v1/reports/{report_id}/reject"].keys()) == {"post"}

    list_params = {p["name"] for p in paths["/api/v1/reports"]["get"]["parameters"]}
    assert {"scope", "status", "start", "end", "limit", "offset"}.issubset(list_params)


@pytest.mark.asyncio
async def test_offline_review_endpoints_error_mapping_and_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify HTTP 404, 409, 422, and Cache-Control: no-store without a live DB."""

    class _DummySession:
        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    class _DummySessionCtx:
        async def __aenter__(self) -> _DummySession:
            return _DummySession()

        async def __aexit__(self, exc_type, exc, tb) -> None:
            return None

    app = create_app()
    app.state.session_factory = lambda: _DummySessionCtx()

    missing_id = uuid.uuid4()
    conflict_id = uuid.uuid4()

    # Verify unauthenticated caller is rejected with 401 before overriding dependency for offline error-mapping test
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as unauth_client:
        assert (await unauth_client.post(f"/api/v1/reports/{missing_id}/submit-for-review")).status_code == 401

    app.dependency_overrides[require_admin_session] = lambda: AdminSessionContext(
        session_id=uuid.uuid4(),
        wallet_address="OfflineTestAdminWallet111111111111111111111111",
        csrf_token="offline-test-csrf",
        issued_at=T0,
        expires_at=T0 + timedelta(hours=12),
    )

    async def fake_submit(session, report_id):
        if report_id == missing_id:
            raise reports_repo.ReportNotFoundError(report_id)
        raise reports_repo.InvalidReportTransitionError(
            report_id=report_id,
            action="submit_for_review",
            current_status="in_review",
            allowed_from=reports_repo.SUBMIT_FOR_REVIEW_ALLOWED_FROM,
        )

    async def fake_decision(session, *, report_id, decision, reviewer, notes=None):
        if report_id == missing_id:
            raise reports_repo.ReportNotFoundError(report_id)
        raise reports_repo.InvalidReportTransitionError(
            report_id=report_id,
            action=decision,
            current_status="rejected",
            allowed_from=reports_repo.REVIEW_DECISION_ALLOWED_FROM,
        )

    monkeypatch.setattr(reports_repo, "submit_report_for_review", fake_submit)
    monkeypatch.setattr(reports_repo, "record_report_review_decision", fake_decision)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 404 on missing report
        r404 = await client.post(f"/api/v1/reports/{missing_id}/submit-for-review")
        assert r404.status_code == 404
        assert r404.headers.get("cache-control") == "no-store"

        # 409 on invalid transition
        r409 = await client.post(f"/api/v1/reports/{conflict_id}/submit-for-review")
        assert r409.status_code == 409
        assert r409.headers.get("cache-control") == "no-store"

        r409_approve = await client.post(
            f"/api/v1/reports/{conflict_id}/approve",
            json={"reviewer": "alice_local", "notes": "Attempting to approve rejected report"},
        )
        assert r409_approve.status_code == 409
        assert r409_approve.headers.get("cache-control") == "no-store"

        # 422 on invalid payloads (missing notes on reject / request-changes, blank reviewer)
        r422_reject = await client.post(
            f"/api/v1/reports/{conflict_id}/reject",
            json={"reviewer": "alice_local", "notes": "   "},
        )
        assert r422_reject.status_code == 422

        r422_changes = await client.post(
            f"/api/v1/reports/{conflict_id}/request-changes",
            json={"reviewer": "alice_local"},
        )
        assert r422_changes.status_code == 422

        r422_reviewer = await client.post(
            f"/api/v1/reports/{conflict_id}/approve",
            json={"reviewer": "   "},
        )
        assert r422_reviewer.status_code == 422

        # 422 on naive datetime or start > end in GET /api/v1/reports
        r422_naive = await client.get("/api/v1/reports", params={"start": "2026-12-10T12:00:00"})
        assert r422_naive.status_code == 422

        r422_range = await client.get(
            "/api/v1/reports",
            params={
                "start": (T0 + timedelta(hours=2)).isoformat(),
                "end": T0.isoformat(),
            },
        )
        assert r422_range.status_code == 422


async def _require_live_engine():
    settings = get_database_settings()
    engine = create_engine_from_url(settings.database_url.get_secret_value())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip("Local PostgreSQL is not reachable")
    return engine


def _make_sample_report(*, status: str = "draft", generated_at: datetime | None = None) -> AiReport:
    ts = generated_at or datetime.now(timezone.utc)
    return AiReport(
        scope_type="market",
        asset_id=None,
        pool_id=None,
        status=status,
        title="Step 3.3 Approval Workflow Test Report",
        report_json={
            "title": "Step 3.3 Approval Workflow Test Report",
            "scope": "market",
            "report_freshness": "current",
            "as_of": ts.isoformat(),
            "generated_at": ts.isoformat(),
        },
        model_name="gemini-3.8-flash",
        prompt_version="smip-report-v1.2",
        generated_at=ts,
        updated_at=ts,
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_full_approval_workflow_history_evidence_immutability_and_no_auto_publish() -> None:
    """Verify draft -> in_review -> changes_requested -> in_review -> approved on PostgreSQL."""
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

            # Seed a draft report with an immutable evidence snapshot inside the rolled-back tx.
            async with scoped_factory() as session:
                report = _make_sample_report(status="draft", generated_at=T0)
                session.add(report)
                await session.flush()
                ev = ReportEvidence(
                    report_id=report.id,
                    evidence_type="token_market_snapshot",
                    source="coingecko",
                    record_id="1",
                    observed_at=T0,
                    ingested_at=T0,
                    evidence_snapshot={"aggregated_price_usd": "62.42"},
                )
                session.add(ev)
                await session.commit()
                report_id = report.id
                evidence_id = ev.id

            admin_settings, admin_priv, admin_wallet = build_test_admin_settings(
                database_url=get_database_settings().database_url,
            )
            app = create_app(engine=engine, settings=admin_settings)
            app.state.engine = engine
            app.state.session_factory = scoped_factory

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                # Verify unauthenticated caller is denied before admin login
                assert (await client.post(f"/api/v1/reports/{report_id}/submit-for-review")).status_code == 401

                await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)

                # 1. Invalid transitions from draft: cannot approve, request-changes, or reject directly
                for endpoint, payload in (
                    ("approve", {"reviewer": "alice_local"}),
                    ("request-changes", {"reviewer": "alice_local", "notes": "Needs edits"}),
                    ("reject", {"reviewer": "alice_local", "notes": "Not ready"}),
                ):
                    bad = await client.post(f"/api/v1/reports/{report_id}/{endpoint}", json=payload)
                    assert bad.status_code == 409

                # 2. Submit draft for review (draft -> in_review)
                sub = await client.post(f"/api/v1/reports/{report_id}/submit-for-review")
                assert sub.status_code == 200
                assert sub.headers.get("cache-control") == "no-store"
                sub_body = sub.json()
                assert sub_body["report"]["status"] == "in_review"
                assert sub_body["approval"] is None
                assert sub_body["report"]["approvals"] == []

                # Duplicate submit-for-review must fail with 409
                dup_sub = await client.post(f"/api/v1/reports/{report_id}/submit-for-review")
                assert dup_sub.status_code == 409

                # Filter GET /api/v1/reports?status=in_review and generation date window
                listed = await client.get(
                    "/api/v1/reports",
                    params={
                        "status": "in_review",
                        "scope": "market",
                        "start": (T0 - timedelta(minutes=1)).isoformat(),
                        "end": (T0 + timedelta(minutes=1)).isoformat(),
                    },
                )
                assert listed.status_code == 200
                listed_ids = [item["id"] for item in listed.json()["items"]]
                assert str(report_id) in listed_ids

                # 3. Request changes (in_review -> draft)
                chg = await client.post(
                    f"/api/v1/reports/{report_id}/request-changes",
                    json={"reviewer": "alice_local", "notes": "Add explicit stale-pool caveat."},
                )
                assert chg.status_code == 200
                chg_body = chg.json()
                assert chg_body["report"]["status"] == "draft"
                assert chg_body["approval"]["decision"] == "changes_requested"
                assert chg_body["approval"]["reviewer"] == "alice_local"
                assert chg_body["approval"]["notes"] == "Add explicit stale-pool caveat."
                assert len(chg_body["report"]["approvals"]) == 1

                # 4. Resubmit (draft -> in_review) and approve (in_review -> approved)
                resub = await client.post(f"/api/v1/reports/{report_id}/submit-for-review")
                assert resub.status_code == 200
                assert resub.json()["report"]["status"] == "in_review"

                appr = await client.post(
                    f"/api/v1/reports/{report_id}/approve",
                    json={"reviewer": "bob_local", "notes": "Verified against snapshots."},
                )
                assert appr.status_code == 200
                appr_body = appr.json()
                assert appr_body["report"]["status"] == "approved"
                assert appr_body["approval"]["decision"] == "approved"
                assert appr_body["approval"]["reviewer"] == "bob_local"

                # Both historical approval rows preserved in detail response
                assert len(appr_body["report"]["approvals"]) == 2
                decisions = {a["decision"] for a in appr_body["report"]["approvals"]}
                assert decisions == {"approved", "changes_requested"}

                # 5. Duplicate approve or subsequent reject on approved report -> 409
                dup_appr = await client.post(
                    f"/api/v1/reports/{report_id}/approve",
                    json={"reviewer": "bob_local", "notes": "Duplicate click"},
                )
                assert dup_appr.status_code == 409

                late_rej = await client.post(
                    f"/api/v1/reports/{report_id}/reject",
                    json={"reviewer": "carol_local", "notes": "Too late"},
                )
                assert late_rej.status_code == 409

                # 6. GET detail confirms evidence intact and approvals preserved
                detail = await client.get(f"/api/v1/reports/{report_id}")
                assert detail.status_code == 200
                detail_body = detail.json()
                assert detail_body["status"] == "approved"
                assert len(detail_body["evidence"]) == 1
                assert detail_body["evidence"][0]["id"] == evidence_id
                assert detail_body["evidence"][0]["evidence_snapshot"] == {"aggregated_price_usd": "62.42"}
                assert len(detail_body["approvals"]) == 2

                # Missing report ID -> 404
                missing = await client.post(
                    f"/api/v1/reports/{uuid.uuid4()}/approve",
                    json={"reviewer": "bob_local"},
                )
                assert missing.status_code == 404

            # Verify DB invariants: exactly 2 approval rows, 0 publications, evidence still immutable
            async with scoped_factory() as session:
                app_count = await session.scalar(
                    select(func.count()).select_from(ReportApproval).where(ReportApproval.report_id == report_id)
                )
                pub_count = await session.scalar(
                    select(func.count()).select_from(ReportPublication).where(ReportPublication.report_id == report_id)
                )
                assert app_count == 2
                assert pub_count == 0

                # Evidence immutability still enforced at PostgreSQL level
                with pytest.raises(DBAPIError):
                    async with session.begin_nested():
                        await session.execute(
                            text("UPDATE report_evidence SET source = 'tampered' WHERE id = :id"),
                            {"id": evidence_id},
                        )

                # Approval history immutability still enforced at PostgreSQL level
                with pytest.raises(DBAPIError):
                    async with session.begin_nested():
                        await session.execute(
                            text("UPDATE report_approvals SET notes = 'rewritten' WHERE report_id = :rid"),
                            {"rid": report_id},
                        )

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_rejection_workflow_blocks_subsequent_approval_and_preserves_evidence() -> None:
    """Verify draft -> in_review -> rejected cannot be approved and keeps evidence intact."""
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

            async with scoped_factory() as session:
                report = _make_sample_report(status="draft", generated_at=T0)
                session.add(report)
                await session.flush()
                session.add(
                    ReportEvidence(
                        report_id=report.id,
                        evidence_type="pool_snapshot",
                        source="geckoterminal",
                        record_id="99",
                        observed_at=T0,
                        ingested_at=T0,
                        evidence_snapshot={"pool_liquidity_usd": "1000000"},
                    )
                )
                await session.commit()
                report_id = report.id

            admin_settings, admin_priv, admin_wallet = build_test_admin_settings(
                database_url=get_database_settings().database_url,
            )
            app = create_app(engine=engine, settings=admin_settings)
            app.state.engine = engine
            app.state.session_factory = scoped_factory

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
                await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)
                assert (await client.post(f"/api/v1/reports/{report_id}/submit-for-review")).status_code == 200

                rej = await client.post(
                    f"/api/v1/reports/{report_id}/reject",
                    json={"reviewer": "reviewer_local", "notes": "Insufficient corroborating history."},
                )
                assert rej.status_code == 200
                assert rej.json()["report"]["status"] == "rejected"
                assert rej.json()["approval"]["decision"] == "rejected"

                # Rejected reports cannot be approved, resubmitted, changed, or rejected again
                assert (
                    await client.post(
                        f"/api/v1/reports/{report_id}/approve",
                        json={"reviewer": "reviewer_local"},
                    )
                ).status_code == 409
                assert (await client.post(f"/api/v1/reports/{report_id}/submit-for-review")).status_code == 409
                assert (
                    await client.post(
                        f"/api/v1/reports/{report_id}/reject",
                        json={"reviewer": "reviewer_local", "notes": "Duplicate reject"},
                    )
                ).status_code == 409

                detail = await client.get(f"/api/v1/reports/{report_id}")
                assert detail.status_code == 200
                assert detail.json()["status"] == "rejected"
                assert len(detail.json()["evidence"]) == 1
                assert len(detail.json()["approvals"]) == 1

            async with scoped_factory() as session:
                pub_count = await session.scalar(
                    select(func.count()).select_from(ReportPublication).where(ReportPublication.report_id == report_id)
                )
                assert pub_count == 0

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_concurrent_review_requests_serialized_by_row_lock() -> None:
    """Verify real two-connection PostgreSQL row locking prevents concurrent conflicts.

    1. Two concurrent `POST /submit-for-review` requests race on the same committed
       draft report -> exactly one succeeds (200) and one fails (409).
    2. While Connection 1 holds a `FOR UPDATE` lock inside `record_report_review_decision`,
       Connection 2 attempting a conflicting decision blocks on the PostgreSQL row lock
       rather than racing; Connection 1 then rolls back cleanly so zero append-only
       `report_approvals` rows are left behind.
    """
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    report_id: uuid.UUID | None = None

    try:
        # Commit a temporary draft report with NO evidence/approvals so teardown can cleanly DELETE it.
        async with session_factory() as session:
            report = _make_sample_report(status="draft", generated_at=T0)
            session.add(report)
            await session.commit()
            report_id = report.id

        admin_settings, admin_priv, admin_wallet = build_test_admin_settings(
            database_url=get_database_settings().database_url,
        )
        app = create_app(engine=engine, settings=admin_settings)
        app.state.engine = engine
        app.state.session_factory = session_factory

        # Part 1: Two concurrent HTTP requests race to submit-for-review
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)
            r1, r2 = await asyncio.gather(
                client.post(f"/api/v1/reports/{report_id}/submit-for-review"),
                client.post(f"/api/v1/reports/{report_id}/submit-for-review"),
            )
        assert sorted([r1.status_code, r2.status_code]) == [200, 409]

        # Part 2: Real row-lock contention between two independent sessions on approve vs reject
        async with session_factory() as s1, session_factory() as s2:
            # Session 1 acquires FOR UPDATE lock and stages an approval (not yet committed)
            await reports_repo.record_report_review_decision(
                s1,
                report_id=report_id,
                decision="approved",
                reviewer="reviewer_1",
                notes="First decision",
            )

            # Session 2 tries to reject the same report and must block on PostgreSQL's row lock
            task2 = asyncio.create_task(
                reports_repo.record_report_review_decision(
                    s2,
                    report_id=report_id,
                    decision="rejected",
                    reviewer="reviewer_2",
                    notes="Conflicting concurrent decision",
                )
            )
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task2), timeout=0.25)

            # Roll back s1 (keeping DB free of committed test approvals); s2 unblocks and finishes cleanly,
            # then roll back s2 as well.
            await s1.rollback()
            report2, approval2, _, _ = await asyncio.wait_for(task2, timeout=2.0)
            assert report2.status == "rejected"
            assert approval2.decision == "rejected"
            await s2.rollback()
    finally:
        async with session_factory() as cleanup:
            if report_id is not None:
                await cleanup.execute(delete(AiReport).where(AiReport.id == report_id))
            if "admin_wallet" in locals():
                await cleanup.execute(
                    delete(AdminAuthSession).where(AdminAuthSession.wallet_address == admin_wallet)
                )
                await cleanup.execute(
                    delete(AdminAuthChallenge).where(AdminAuthChallenge.wallet_address == admin_wallet)
                )
            await cleanup.commit()
        await engine.dispose()
