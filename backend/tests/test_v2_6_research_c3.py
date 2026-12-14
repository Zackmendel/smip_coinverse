"""Focused V2.6-C3 tests: private research request submission, client idempotency,
atomic UTC daily quota, pipeline claiming/leases/recovery/deactivation/dedup,
private report generation & validation reuse, Subscriber Review Desk,
Telegram destination boundary, and cross-tenant/public isolation.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy import text

from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.main import create_app
from backend.models.intelligence import AiReport
from backend.models.registry import Asset, Pool
from backend.models.snapshots import TokenMarketSnapshot
from backend.models.workspace import UserResearchRequest
from backend.pipeline.research_requests import (
    fail_deactivated_pending_requests,
    recover_stale_research_leases,
    run_subscriber_research_stage,
)
from backend.reporting.schemas import (
    EvidencePackage,
    GeminiUsageMetadata,
    GeneratedReportContent,
    NumericClaim,
    ReportGenerationError,
    ReportObservation,
)
from backend.tests.auth_helpers import (
    TEST_ORIGIN,
    authenticate_admin_client,
    build_test_admin_settings,
    generate_test_solana_keypair,
    sign_message_b58,
)


def _get_live_app_url() -> str | None:
    settings = get_database_settings()
    if settings.database_url is None:
        return None
    return settings.database_url.get_secret_value()


def _get_live_migrator_url() -> str | None:
    settings = get_database_settings()
    if settings.database_migration_url is None:
        return None
    return settings.database_migration_url.get_secret_value()


async def _require_live_engines():
    app_url = _get_live_app_url()
    mig_url = _get_live_migrator_url()
    if not app_url or not mig_url:
        pytest.skip("DATABASE_URL or DATABASE_MIGRATION_URL not configured")
    app_engine = create_engine_from_url(app_url)
    mig_engine = create_engine_from_url(mig_url)
    try:
        async with app_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        await app_engine.dispose()
        await mig_engine.dispose()
        pytest.skip(f"PostgreSQL not reachable: {exc}")
    return app_engine, mig_engine


async def _authenticate_wallet_client(
    client: httpx.AsyncClient,
    *,
    wallet_address: str,
    private_key,
) -> dict[str, str]:
    challenge_resp = await client.post(
        "/api/v1/auth/challenge",
        json={"wallet_address": wallet_address},
        headers={"Origin": TEST_ORIGIN},
    )
    assert challenge_resp.status_code == 200, challenge_resp.text
    challenge = challenge_resp.json()
    sig = sign_message_b58(private_key, challenge["message"])
    verify_resp = await client.post(
        "/api/v1/auth/verify",
        json={
            "challenge_id": challenge["challenge_id"],
            "wallet_address": wallet_address,
            "signature": sig,
        },
        headers={"Origin": TEST_ORIGIN},
    )
    assert verify_resp.status_code == 200, verify_resp.text
    csrf = verify_resp.json()["csrf_token"]
    assert csrf
    return {"Origin": TEST_ORIGIN, "X-CSRF-Token": csrf}


class _DeterministicStubGeminiClient:
    """Offline Gemini test double returning evidence-backed GeneratedReportContent."""

    def __init__(self, *, fail_times: int = 0) -> None:
        self.model_name = "gemini-stub-c3"
        self.prompt_version = "v2-c3-test"
        self.calls = 0
        self.fail_times = fail_times
        self.last_usage_metadata: GeminiUsageMetadata | None = None
        self.last_custom_instructions: str | None = None

    async def generate_report(self, package: EvidencePackage) -> GeneratedReportContent:
        self.calls += 1
        self.last_custom_instructions = package.custom_instructions
        if self.calls <= self.fail_times:
            raise ReportGenerationError("Simulated transient Gemini 503 timeout")

        self.last_usage_metadata = GeminiUsageMetadata(
            model_name=self.model_name,
            prompt_token_count=200,
            candidates_token_count=120,
            total_token_count=320,
        )

        # Build a valid evidence-grounded numeric claim from the first token_market_snapshot if present.
        first_item = package.items[0] if package.items else None
        ev_refs = [first_item.evidence_id] if first_item else []
        obs_list: list[ReportObservation] = []

        if first_item is not None and "aggregated_price_usd" in first_item.snapshot:
            price_val = str(first_item.snapshot["aggregated_price_usd"])
            obs_list.append(
                ReportObservation(
                    statement=f"Observed price is ${price_val} USD based on verified snapshot evidence.",
                    classification="fact",
                    evidence_ids=[first_item.evidence_id],
                    numeric_claims=[
                        NumericClaim(
                            metric="Spot price",
                            value=price_val,
                            unit="usd",
                            evidence_id=first_item.evidence_id,
                            evidence_field="aggregated_price_usd",
                            display_precision=2,
                        )
                    ],
                )
            )
        elif first_item is not None:
            obs_list.append(
                ReportObservation(
                    statement="Verified evidence item inspected for this scope.",
                    classification="fact",
                    evidence_ids=[first_item.evidence_id],
                    numeric_claims=[],
                )
            )

        return GeneratedReportContent(
            title=f"Private {package.report_type} for {package.subject_label}",
            scope=package.scope,
            report_freshness=package.report_freshness,
            generated_at=package.as_of.isoformat(),
            as_of=package.as_of.isoformat(),
            executive_summary="Evidence-backed private subscriber research summary.",
            market_conditions="Derived strictly from persisted PostgreSQL observations.",
            key_observations=obs_list,
            positive_developments=[],
            risk_factors=[],
            intelligence_events=[],
            limitations=["Test fixture coverage only."],
            confidence="medium",
            evidence_references=ev_refs,
        )


# ---------------------------------------------------------------------------
# Unit tests: OpenAPI route registration
# ---------------------------------------------------------------------------


def test_v2_6_c3_workspace_openapi_routes_registered() -> None:
    app = create_app()
    paths = app.openapi()["paths"]
    assert set(paths["/api/v1/workspace/research-requests"].keys()) == {"get", "post"}
    assert set(paths["/api/v1/workspace/research-requests/{request_id}"].keys()) == {"get"}
    assert set(paths["/api/v1/workspace/reports"].keys()) == {"get"}
    assert set(paths["/api/v1/workspace/reports/{report_id}"].keys()) == {"get"}
    assert set(paths["/api/v1/workspace/reports/{report_id}/social-draft"].keys()) == {"patch"}
    assert set(paths["/api/v1/workspace/reports/{report_id}/telegram-preview"].keys()) == {"get"}
    assert set(paths["/api/v1/workspace/reports/{report_id}/submit-for-review"].keys()) == {"post"}
    assert set(paths["/api/v1/workspace/reports/{report_id}/approve"].keys()) == {"post"}
    assert set(paths["/api/v1/workspace/reports/{report_id}/request-changes"].keys()) == {"post"}
    assert set(paths["/api/v1/workspace/reports/{report_id}/reject"].keys()) == {"post"}
    assert set(paths["/api/v1/workspace/telegram/status"].keys()) == {"get"}


# ---------------------------------------------------------------------------
# Live PostgreSQL integration test: full C3 lifecycle, quota, processing & isolation
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_6_c3_research_quota_processing_review_desk_and_isolation() -> None:
    app_engine, mig_engine = await _require_live_engines()
    app_sf = create_session_factory(app_engine)
    mig_sf = create_session_factory(mig_engine)

    # Use quota=2 in test settings so quota exhaustion is verified cleanly in 3 calls.
    test_settings, admin_priv, admin_wallet = build_test_admin_settings(
        database_url=SecretStr(_get_live_app_url() or ""),
        v2_subscriber_daily_research_quota=2,
        v2_subscriber_max_requests_per_cycle=2,
        v2_subscriber_request_max_attempts=2,
    )
    sub_a_priv, sub_a_wallet = generate_test_solana_keypair()
    sub_b_priv, sub_b_wallet = generate_test_solana_keypair()
    sub_deact_priv, sub_deact_wallet = generate_test_solana_keypair()

    tag = uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc)
    test_asset_id = uuid.uuid4()
    test_pool_id = uuid.uuid4()
    created_wallets = [admin_wallet, sub_a_wallet, sub_b_wallet, sub_deact_wallet]
    created_report_ids: list[uuid.UUID] = []

    try:
        # Seed isolated test asset, fresh market snapshot, and pool
        async with mig_sf() as msession:
            asset = Asset(
                id=test_asset_id,
                symbol=f"C3{tag[:3].upper()}",
                name=f"C3 Test Asset {tag}",
                mint_address=f"C3Mint{tag}11111111111111111111111111111111",
                is_active=True,
                is_watchlist=False,
            )
            pool = Pool(
                id=test_pool_id,
                pool_address=f"C3Pool{tag}11111111111111111111111111111111",
                network="solana",
                name=f"C3{tag[:3].upper()} / USDC",
                monitoring_status="monitored",
                monitoring_tier=1,
            )
            msession.add_all([asset, pool])
            await msession.flush()
            msession.add(
                TokenMarketSnapshot(
                    asset_id=test_asset_id,
                    source="coingecko",
                    aggregated_price_usd=Decimal("123.45"),
                    aggregated_market_cap_usd=Decimal("500000000"),
                    aggregated_volume_24h_usd=Decimal("25000000"),
                    price_change_24h_pct=Decimal("4.20"),
                    observed_at=now - timedelta(minutes=2),
                )
            )
            await msession.commit()

        app = create_app(engine=app_engine, settings=test_settings)
        app.state.engine = app_engine
        app.state.session_factory = app_sf
        app.state.settings = test_settings
        transport = httpx.ASGITransport(app=app)

        # 1. Unauthenticated visitors denied on all C3 workspace routes
        async with httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as anon:
            for path in (
                "/api/v1/workspace/research-requests",
                "/api/v1/workspace/reports",
                "/api/v1/workspace/telegram/status",
            ):
                assert (await anon.get(path)).status_code == 401

        # 2. Admin adds 3 subscribers (Sub A, Sub B, Sub Deactivated)
        async with httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as admin_client:
            admin_csrf = await authenticate_admin_client(
                admin_client, priv_key=admin_priv, wallet_address=admin_wallet
            )
            admin_headers = {"Origin": TEST_ORIGIN, "X-CSRF-Token": admin_csrf}
            user_ids: dict[str, str] = {}
            for label, wallet in (
                ("Sub A", sub_a_wallet),
                ("Sub B", sub_b_wallet),
                ("Sub Deact", sub_deact_wallet),
            ):
                r = await admin_client.post(
                    "/api/v1/admin/users",
                    json={"wallet_address": wallet, "display_label": label},
                    headers=admin_headers,
                )
                assert r.status_code == 201, r.text
                user_ids[label] = r.json()["id"]

        async with (
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as client_a,
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as client_b,
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as client_deact,
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as public_client,
        ):
            headers_a = await _authenticate_wallet_client(
                client_a, wallet_address=sub_a_wallet, private_key=sub_a_priv
            )
            headers_b = await _authenticate_wallet_client(
                client_b, wallet_address=sub_b_wallet, private_key=sub_b_priv
            )
            headers_deact = await _authenticate_wallet_client(
                client_deact, wallet_address=sub_deact_wallet, private_key=sub_deact_priv
            )

            # 3. Validation checks (bad scope alignment -> 422, missing asset -> 404, missing CSRF -> 403)
            assert (
                await client_a.post(
                    "/api/v1/workspace/research-requests",
                    json={
                        "client_idempotency_key": f"bad-csrf-{tag}",
                        "report_type": "token_research",
                        "scope_type": "asset",
                        "asset_id": str(test_asset_id),
                    },
                    headers={"Origin": TEST_ORIGIN},
                )
            ).status_code == 403

            assert (
                await client_a.post(
                    "/api/v1/workspace/research-requests",
                    json={
                        "client_idempotency_key": f"bad-scope-{tag}",
                        "report_type": "token_research",
                        "scope_type": "ecosystem",
                    },
                    headers=headers_a,
                )
            ).status_code == 422

            assert (
                await client_a.post(
                    "/api/v1/workspace/research-requests",
                    json={
                        "client_idempotency_key": f"bad-asset-{tag}",
                        "report_type": "token_research",
                        "scope_type": "asset",
                        "asset_id": str(uuid.uuid4()),
                    },
                    headers=headers_a,
                )
            ).status_code == 404

            # 4. Submit Request 1 for Sub A + verify client idempotency does NOT consume quota
            req1_resp = await client_a.post(
                "/api/v1/workspace/research-requests",
                json={
                    "client_idempotency_key": f"idem-a-1-{tag}",
                    "report_type": "token_research",
                    "scope_type": "asset",
                    "asset_id": str(test_asset_id),
                    "custom_instructions": "Focus on spot price and volume.",
                },
                headers=headers_a,
            )
            assert req1_resp.status_code == 201, req1_resp.text
            assert req1_resp.json()["created"] is True
            assert req1_resp.json()["used_today_utc"] == 1
            assert req1_resp.json()["remaining_today_utc"] == 1
            req1_id = req1_resp.json()["request"]["id"]

            # Replay same idempotency key -> 200, same ID, still used_today_utc == 1
            req1_replay = await client_a.post(
                "/api/v1/workspace/research-requests",
                json={
                    "client_idempotency_key": f"idem-a-1-{tag}",
                    "report_type": "token_research",
                    "scope_type": "asset",
                    "asset_id": str(test_asset_id),
                },
                headers=headers_a,
            )
            assert req1_replay.status_code == 200
            assert req1_replay.json()["created"] is False
            assert req1_replay.json()["request"]["id"] == req1_id
            assert req1_replay.json()["used_today_utc"] == 1

            # Submit Request 2 (hits quota=2), then Request 3 -> 429 Too Many Requests
            req2_resp = await client_a.post(
                "/api/v1/workspace/research-requests",
                json={
                    "client_idempotency_key": f"idem-a-2-{tag}",
                    "report_type": "price_movement",
                    "scope_type": "asset",
                    "asset_id": str(test_asset_id),
                },
                headers=headers_a,
            )
            assert req2_resp.status_code == 201
            assert req2_resp.json()["remaining_today_utc"] == 0
            req2_id = req2_resp.json()["request"]["id"]

            req3_over_quota = await client_a.post(
                "/api/v1/workspace/research-requests",
                json={
                    "client_idempotency_key": f"idem-a-3-{tag}",
                    "report_type": "onchain_activity",
                    "scope_type": "ecosystem",
                },
                headers=headers_a,
            )
            assert req3_over_quota.status_code == 429

            # Cross-tenant request GET returns 404 for Sub B
            assert (
                await client_b.get(f"/api/v1/workspace/research-requests/{req1_id}")
            ).status_code == 404

            # 5. Sub Deact submits a request, then admin deactivates Sub Deact
            deact_req_resp = await client_deact.post(
                "/api/v1/workspace/research-requests",
                json={
                    "client_idempotency_key": f"idem-deact-1-{tag}",
                    "report_type": "token_research",
                    "scope_type": "asset",
                    "asset_id": str(test_asset_id),
                },
                headers=headers_deact,
            )
            assert deact_req_resp.status_code == 201
            deact_req_id = deact_req_resp.json()["request"]["id"]

            async with httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as admin_client:
                admin_csrf = await authenticate_admin_client(
                    admin_client, priv_key=admin_priv, wallet_address=admin_wallet
                )
                deact_r = await admin_client.post(
                    f"/api/v1/admin/users/{user_ids['Sub Deact']}/deactivate",
                    headers={"Origin": TEST_ORIGIN, "X-CSRF-Token": admin_csrf},
                )
                assert deact_r.status_code == 200

            # 6. Pipeline processing:
            #    - Fails deactivated user's pending request permanently with 0 Gemini calls
            #    - Transient failure on attempt 1 of req1 -> requeues with 15m backoff
            #    - Max per cycle = 1 bounds processing to req1
            failing_stub = _DeterministicStubGeminiClient(fail_times=1)
            t0 = now + timedelta(minutes=1)
            sum_cycle1 = await run_subscriber_research_stage(
                app_sf,
                gemini_client=failing_stub,
                max_requests_per_cycle=1,
                global_daily_gemini_limit=100,
                now_fn=lambda: t0,
            )
            assert sum_cycle1.deactivated_failed >= 1
            assert sum_cycle1.claimed == 1
            assert sum_cycle1.retried_transient == 1
            assert sum_cycle1.gemini_calls == 1

            # Verify deactivated request failed permanently
            async with app_sf() as check_s:
                deact_row = await check_s.get(UserResearchRequest, uuid.UUID(deact_req_id))
                assert deact_row is not None
                assert deact_row.status == "failed"
                assert deact_row.failure_kind == "permanent"
                assert deact_row.error_message == "account_deactivated"
                assert deact_row.attempts == 0

                # Verify req1 is pending with backoff
                req1_row = await check_s.get(UserResearchRequest, uuid.UUID(req1_id))
                assert req1_row is not None
                assert req1_row.status == "pending"
                assert req1_row.attempts == 1
                assert req1_row.next_retry_after == t0 + timedelta(minutes=15)

            # 7. Next cycle after backoff: processes req1 & req2 successfully!
            ok_stub = _DeterministicStubGeminiClient(fail_times=0)
            t1 = t0 + timedelta(minutes=16)
            sum_cycle2 = await run_subscriber_research_stage(
                app_sf,
                gemini_client=ok_stub,
                max_requests_per_cycle=2,
                global_daily_gemini_limit=100,
                now_fn=lambda: t1,
            )
            assert sum_cycle2.completed == 2
            assert sum_cycle2.gemini_calls == 2
            assert ok_stub.last_custom_instructions is None or isinstance(
                ok_stub.last_custom_instructions, str
            )

            req1_done = (
                await client_a.get(f"/api/v1/workspace/research-requests/{req1_id}")
            ).json()
            assert req1_done["status"] == "completed"
            rep1_id = req1_done["resulting_report_id"]
            assert rep1_id is not None
            created_report_ids.append(uuid.UUID(rep1_id))

            req2_done = (
                await client_a.get(f"/api/v1/workspace/research-requests/{req2_id}")
            ).json()
            assert req2_done["status"] == "completed"
            rep2_id = req2_done["resulting_report_id"]
            assert rep2_id is not None
            created_report_ids.append(uuid.UUID(rep2_id))

            # 8. Test stale-lease recovery + pre-Gemini trigger_key deduplication:
            #    Simulate crash after report commit by resetting req2 to expired claimed lease
            async with mig_sf() as msession:
                await msession.execute(
                    text(
                        """
                        UPDATE user_research_requests
                        SET status = 'claimed',
                            resulting_report_id = NULL,
                            completed_at = NULL,
                            attempts = 1,
                            claimed_at = :claimed_at,
                            lease_expires_at = :lease_exp
                        WHERE id = :rid
                        """
                    ),
                    {
                        "rid": uuid.UUID(req2_id),
                        "claimed_at": t1 - timedelta(minutes=20),
                        "lease_exp": t1 - timedelta(minutes=5),
                    },
                )
                await msession.commit()

            zero_call_stub = _DeterministicStubGeminiClient(fail_times=0)
            t2 = t1 + timedelta(minutes=1)
            # First recover stale lease -> requeued with 15m backoff
            sum_recover = await run_subscriber_research_stage(
                app_sf,
                gemini_client=zero_call_stub,
                max_requests_per_cycle=2,
                global_daily_gemini_limit=100,
                now_fn=lambda: t2,
            )
            assert sum_recover.stale_requeued >= 1
            assert zero_call_stub.calls == 0

            # After backoff, claim recovers via existing trigger_key WITHOUT calling Gemini!
            t3 = t2 + timedelta(minutes=16)
            sum_dedup = await run_subscriber_research_stage(
                app_sf,
                gemini_client=zero_call_stub,
                max_requests_per_cycle=2,
                global_daily_gemini_limit=100,
                now_fn=lambda: t3,
            )
            assert sum_dedup.deduped_existing_report == 1
            assert sum_dedup.gemini_calls == 0
            assert zero_call_stub.calls == 0

            # 9. Public exclusion & Cross-tenant 404 on private reports
            assert (await public_client.get(f"/api/v1/reports/{rep1_id}")).status_code == 404
            pub_list_ids = [
                r["id"] for r in (await public_client.get("/api/v1/reports")).json()["items"]
            ]
            assert rep1_id not in pub_list_ids

            assert (await client_b.get("/api/v1/workspace/reports")).json()["items"] == []
            assert (await client_b.get(f"/api/v1/workspace/reports/{rep1_id}")).status_code == 404
            assert (
                await client_b.patch(
                    f"/api/v1/workspace/reports/{rep1_id}/social-draft",
                    json={"social_draft_text": "hijack"},
                    headers=headers_b,
                )
            ).status_code == 404
            assert (
                await client_b.post(
                    f"/api/v1/workspace/reports/{rep1_id}/submit-for-review",
                    headers=headers_b,
                )
            ).status_code == 404

            # 10. Subscriber Review Desk workflow for Sub A
            rep1_detail = (await client_a.get(f"/api/v1/workspace/reports/{rep1_id}")).json()
            assert rep1_detail["visibility"] == "private"
            assert rep1_detail["validation_status"] == "passed"
            assert rep1_detail["status"] == "draft"
            assert len(rep1_detail["evidence"]) >= 1

            # Edit social draft + check Telegram preview
            draft_resp = await client_a.patch(
                f"/api/v1/workspace/reports/{rep1_id}/social-draft",
                json={"social_draft_text": "Custom subscriber brief: SOL spot $123.45"},
                headers=headers_a,
            )
            assert draft_resp.status_code == 200
            prev_resp = await client_a.get(
                f"/api/v1/workspace/reports/{rep1_id}/telegram-preview"
            )
            assert prev_resp.status_code == 200
            assert prev_resp.json()["uses_custom_draft"] is True
            assert "Custom subscriber brief" in prev_resp.json()["preview_html"]
            assert prev_resp.json()["publishing_available"] is False

            # Submit -> Request Changes -> Resubmit -> Approve (append-only approvals, zero auto-publish)
            assert (
                await client_a.post(
                    f"/api/v1/workspace/reports/{rep1_id}/submit-for-review",
                    headers=headers_a,
                )
            ).status_code == 200

            rc_resp = await client_a.post(
                f"/api/v1/workspace/reports/{rep1_id}/request-changes",
                json={"notes": "Tighten caveat wording"},
                headers=headers_a,
            )
            assert rc_resp.status_code == 200
            assert rc_resp.json()["report"]["status"] == "draft"
            assert rc_resp.json()["approval"]["decision"] == "changes_requested"

            assert (
                await client_a.post(
                    f"/api/v1/workspace/reports/{rep1_id}/submit-for-review",
                    headers=headers_a,
                )
            ).status_code == 200

            # Sub B still cannot approve Sub A's in_review report -> 404
            assert (
                await client_b.post(
                    f"/api/v1/workspace/reports/{rep1_id}/approve",
                    json={"notes": "unauthorized"},
                    headers=headers_b,
                )
            ).status_code == 404

            app_resp = await client_a.post(
                f"/api/v1/workspace/reports/{rep1_id}/approve",
                json={"notes": "Verified against evidence"},
                headers=headers_a,
            )
            assert app_resp.status_code == 200
            approved_rep = app_resp.json()["report"]
            assert approved_rep["status"] == "approved"
            assert len(approved_rep["approvals"]) == 2
            assert approved_rep["publications"] == []

            # Telegram status explicitly reports verification pending approval
            tg_stat = await client_a.get("/api/v1/workspace/telegram/status")
            assert tg_stat.status_code == 200
            assert tg_stat.json()["verified_destinations_supported"] is False
            assert tg_stat.json()["status"] == "verification_workflow_pending_approval"

    finally:
        async with mig_sf() as msession:
            user_rows = (
                await msession.execute(
                    text("SELECT id FROM users WHERE wallet_address = ANY(:wallets)"),
                    {"wallets": created_wallets},
                )
            ).scalars().all()
            if user_rows:
                req_keys = (
                    await msession.execute(
                        text("SELECT trigger_key FROM user_research_requests WHERE user_id = ANY(:uids)"),
                        {"uids": list(user_rows)},
                    )
                ).scalars().all()
                if req_keys:
                    await msession.execute(
                        text("DELETE FROM report_trigger_claims WHERE trigger_key = ANY(:tkeys)"),
                        {"tkeys": list(req_keys)},
                    )
                await msession.execute(
                    text("DELETE FROM user_research_requests WHERE user_id = ANY(:uids)"),
                    {"uids": list(user_rows)},
                )
                rep_rows = (
                    await msession.execute(
                        text("SELECT id FROM ai_reports WHERE owner_user_id = ANY(:uids)"),
                        {"uids": list(user_rows)},
                    )
                ).scalars().all()
                all_rids = list(set(rep_rows) | set(created_report_ids))
                if all_rids:
                    await msession.execute(
                        text("ALTER TABLE report_approvals DISABLE TRIGGER USER")
                    )
                    await msession.execute(
                        text("ALTER TABLE report_evidence DISABLE TRIGGER USER")
                    )
                    try:
                        await msession.execute(
                            text("DELETE FROM report_approvals WHERE report_id = ANY(:rids)"),
                            {"rids": all_rids},
                        )
                        await msession.execute(
                            text("DELETE FROM report_evidence WHERE report_id = ANY(:rids)"),
                            {"rids": all_rids},
                        )
                    finally:
                        await msession.execute(
                            text("ALTER TABLE report_approvals ENABLE TRIGGER USER")
                        )
                        await msession.execute(
                            text("ALTER TABLE report_evidence ENABLE TRIGGER USER")
                        )
                    await msession.execute(
                        text("DELETE FROM report_relations WHERE report_id = ANY(:rids)"),
                        {"rids": all_rids},
                    )
                    await msession.execute(
                        text("DELETE FROM ai_reports WHERE id = ANY(:rids)"),
                        {"rids": all_rids},
                    )
                await msession.execute(
                    text("DELETE FROM admin_auth_sessions WHERE user_id = ANY(:uids)"),
                    {"uids": list(user_rows)},
                )
                await msession.execute(
                    text("DELETE FROM users WHERE id = ANY(:uids)"),
                    {"uids": list(user_rows)},
                )
            await msession.execute(
                text("DELETE FROM admin_auth_challenges WHERE wallet_address = ANY(:wallets)"),
                {"wallets": created_wallets},
            )
            await msession.execute(
                text("DELETE FROM token_market_snapshots WHERE asset_id = :aid"),
                {"aid": test_asset_id},
            )
            await msession.execute(
                text("DELETE FROM pools WHERE id = :pid"),
                {"pid": test_pool_id},
            )
            await msession.execute(
                text("DELETE FROM assets WHERE id = :aid"),
                {"aid": test_asset_id},
            )
            await msession.commit()

        await app_engine.dispose()
        await mig_engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_6_c3_shared_global_gemini_cycle_and_daily_budgets() -> None:
    """Verify subscriber research generation shares and respects the global Gemini
    per-cycle (2) and daily UTC (6) limits via report_trigger_claims without burning retries."""
    app_engine, mig_engine = await _require_live_engines()
    app_sf = create_session_factory(app_engine)
    mig_sf = create_session_factory(mig_engine)

    tag = uuid.uuid4().hex[:8]
    # Isolated future UTC day so test never collides with real pipeline report_trigger_claims.
    test_day = datetime(2027, 3, 15, 12, 0, 0, tzinfo=timezone.utc)
    next_day = datetime(2027, 3, 16, 0, 5, 0, tzinfo=timezone.utc)

    test_user_id = uuid.uuid4()
    test_asset_id = uuid.uuid4()
    req1_id = uuid.uuid4()
    req2_id = uuid.uuid4()
    req3_id = uuid.uuid4()
    pub_claim_key = f"test_v26_c3_public_claim_{tag}"
    created_report_ids: list[uuid.UUID] = []

    try:
        async with mig_sf() as msession:
            await msession.execute(
                text(
                    "INSERT INTO users (id, wallet_address, role, display_label, is_active) "
                    "VALUES (:id, :wallet, 'subscriber', 'Budget Test Sub', true)"
                ),
                {"id": test_user_id, "wallet": f"BudgetWallet{tag}11111111111111111111111"},
            )
            msession.add(
                Asset(
                    id=test_asset_id,
                    symbol=f"BG{tag[:3].upper()}",
                    name=f"Budget Asset {tag}",
                    mint_address=f"BudgetMint{tag}111111111111111111111111111",
                    is_active=True,
                    is_watchlist=False,
                )
            )
            await msession.flush()
            msession.add(
                TokenMarketSnapshot(
                    asset_id=test_asset_id,
                    source="coingecko",
                    aggregated_price_usd=Decimal("50.00"),
                    aggregated_market_cap_usd=Decimal("100000000"),
                    aggregated_volume_24h_usd=Decimal("5000000"),
                    price_change_24h_pct=Decimal("1.50"),
                    observed_at=test_day - timedelta(minutes=2),
                )
            )
            # Seed a simulated public editorial claim on test_day that already used 5 daily attempts
            await msession.execute(
                text(
                    "INSERT INTO report_trigger_claims "
                    "(trigger_key, trigger_type, scope_type, scope_identifier, status, attempts, max_attempts, claimed_at, last_attempt_at, completed_at) "
                    "VALUES (:tk, 'daily_brief', 'ecosystem', 'ecosystem:daily_brief', 'completed', 5, 5, :ts, :ts, :ts)"
                ),
                {"tk": pub_claim_key, "ts": test_day - timedelta(hours=1)},
            )
            # Seed 3 pending subscriber requests
            for idx, rid in enumerate((req1_id, req2_id, req3_id), start=1):
                msession.add(
                    UserResearchRequest(
                        id=rid,
                        user_id=test_user_id,
                        quota_date_utc=test_day.date(),
                        client_idempotency_key=f"budget-idem-{tag}-{idx}",
                        report_type="token_research",
                        scope_type="asset",
                        asset_id=test_asset_id,
                        trigger_key=f"sub_req:{rid}",
                        status="pending",
                        attempts=0,
                        max_attempts=2,
                        created_at=test_day - timedelta(minutes=10 - idx),
                    )
                )
            await msession.commit()

        stub = _DeterministicStubGeminiClient(fail_times=0)

        # 1. Per-cycle cap exhausted by public reports (remaining_cycle_gemini_budget = 0)
        #    -> 0 Gemini calls, pending requests untouched.
        s_zero = await run_subscriber_research_stage(
            app_sf,
            gemini_client=stub,
            max_requests_per_cycle=2,
            remaining_cycle_gemini_budget=0,
            global_daily_gemini_limit=6,
            now_fn=lambda: test_day,
        )
        assert s_zero.gemini_calls == 0
        assert s_zero.skipped_reason == "per_cycle_budget_exhausted"
        assert stub.calls == 0

        # 2. Combined per-cycle & daily cap: public already used 5/6 daily and 1/2 this cycle.
        #    Even though max_requests_per_cycle=2, remaining_cycle_gemini_budget=1 caps this cycle to 1 call
        #    (bringing total daily attempts in report_trigger_claims to 6/6).
        s_one = await run_subscriber_research_stage(
            app_sf,
            gemini_client=stub,
            max_requests_per_cycle=2,
            remaining_cycle_gemini_budget=1,
            global_daily_gemini_limit=6,
            now_fn=lambda: test_day,
        )
        assert s_one.gemini_calls == 1
        assert s_one.completed == 1
        assert len(s_one.llm_usage) == 1
        assert stub.calls == 1

        # 3. Next cycle on the SAME UTC day (remaining_cycle_gemini_budget=2, but daily 6/6 is now full!)
        #    -> deferred by shared global daily cap, 0 Gemini calls, req2 stays pending with attempts=0!
        s_daily_cap = await run_subscriber_research_stage(
            app_sf,
            gemini_client=stub,
            max_requests_per_cycle=2,
            remaining_cycle_gemini_budget=2,
            global_daily_gemini_limit=6,
            now_fn=lambda: test_day + timedelta(minutes=15),
        )
        assert s_daily_cap.gemini_calls == 0
        assert s_daily_cap.deferred_budget == 1
        assert s_daily_cap.skipped_reason == "daily_limit_reached"
        assert stub.calls == 1

        async with app_sf() as check_s:
            r1 = await check_s.get(UserResearchRequest, req1_id)
            r2 = await check_s.get(UserResearchRequest, req2_id)
            assert r1 is not None and r1.status == "completed" and r1.resulting_report_id is not None
            created_report_ids.append(r1.resulting_report_id)
            # Deferred request was NOT burned
            assert r2 is not None and r2.status == "pending" and r2.attempts == 0

        # 4. Next UTC day -> daily budget resets, deferred req2 & req3 now run cleanly (max 2 per cycle)
        s_next_day = await run_subscriber_research_stage(
            app_sf,
            gemini_client=stub,
            max_requests_per_cycle=2,
            remaining_cycle_gemini_budget=2,
            global_daily_gemini_limit=6,
            now_fn=lambda: next_day,
        )
        assert s_next_day.gemini_calls == 2
        assert s_next_day.completed == 2
        assert stub.calls == 3

        async with app_sf() as check_s:
            for rid in (req2_id, req3_id):
                rr = await check_s.get(UserResearchRequest, rid)
                assert rr is not None and rr.status == "completed" and rr.resulting_report_id is not None
                created_report_ids.append(rr.resulting_report_id)

    finally:
        async with mig_sf() as msession:
            await msession.execute(
                text("DELETE FROM report_trigger_claims WHERE trigger_key = ANY(:tkeys)"),
                {
                    "tkeys": [
                        pub_claim_key,
                        f"sub_req:{req1_id}",
                        f"sub_req:{req2_id}",
                        f"sub_req:{req3_id}",
                    ]
                },
            )
            await msession.execute(
                text("DELETE FROM user_research_requests WHERE user_id = :uid"),
                {"uid": test_user_id},
            )
            if created_report_ids:
                await msession.execute(text("ALTER TABLE report_evidence DISABLE TRIGGER USER"))
                try:
                    await msession.execute(
                        text("DELETE FROM report_evidence WHERE report_id = ANY(:rids)"),
                        {"rids": created_report_ids},
                    )
                finally:
                    await msession.execute(text("ALTER TABLE report_evidence ENABLE TRIGGER USER"))
                await msession.execute(
                    text("DELETE FROM report_relations WHERE report_id = ANY(:rids)"),
                    {"rids": created_report_ids},
                )
                await msession.execute(
                    text("DELETE FROM ai_reports WHERE id = ANY(:rids)"),
                    {"rids": created_report_ids},
                )
            await msession.execute(text("DELETE FROM users WHERE id = :uid"), {"uid": test_user_id})
            await msession.execute(
                text("DELETE FROM token_market_snapshots WHERE asset_id = :aid"),
                {"aid": test_asset_id},
            )
            await msession.execute(text("DELETE FROM assets WHERE id = :aid"), {"aid": test_asset_id})
            await msession.commit()

        await app_engine.dispose()
        await mig_engine.dispose()
