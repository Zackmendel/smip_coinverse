"""Focused V2.7-C2 live-PostgreSQL tests for bounded auth & rate-limit housekeeping:
retention rules, batch limits, idempotency, 6-hour cadence, failure isolation,
retry after failure, and append-only business table preservation.
"""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import text

from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.ingestion.context import IngestionContext
from backend.models.auth import AdminAuthChallenge, AdminAuthSession, ApiRateLimitBucket
from backend.pipeline.housekeeping import (
    HousekeepingStageSummary,
    is_housekeeping_due,
    run_housekeeping_stage,
)
from backend.pipeline.orchestrator import run_pipeline_once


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


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_7_c2_housekeeping_retention_batching_idempotency_and_safety() -> None:
    """Verify exact 24h challenge retention, 7d session retention, expired bucket pruning,
    bounded batching, idempotency, and zero mutation of protected business tables."""
    app_engine, mig_engine = await _require_live_engines()
    app_sf = create_session_factory(app_engine)
    mig_sf = create_session_factory(mig_engine)

    tag = uuid.uuid4().hex[:8]
    # Use a fixed far-past reference clock (`now_ref`) far earlier than today so our test
    # rows have timestamps strictly older than real rows, OR use a clean current `now_ref`
    # and assert strictly on our own seeded ephemeral IDs!
    now_ref = datetime.now(timezone.utc)
    test_user_id = uuid.uuid4()
    test_wallet = f"HKWallet{tag}111111111111111111111111111"

    # Challenge IDs (5 cases)
    ch_old_expired = uuid.uuid4()      # expires_at = now - 25h -> DELETE
    ch_recent_expired = uuid.uuid4()   # expires_at = now - 12h -> KEEP
    ch_old_consumed = uuid.uuid4()     # consumed_at = now - 26h -> DELETE
    ch_recent_consumed = uuid.uuid4()  # consumed_at = now - 6h -> KEEP
    ch_active = uuid.uuid4()           # expires_at = now + 5m, consumed_at=None -> KEEP

    # Session IDs (4 cases)
    sess_active = uuid.uuid4()         # expires_at = now + 6h, revoked_at=None -> KEEP
    sess_recent_revoked = uuid.uuid4() # revoked_at = now - 2d -> KEEP
    sess_old_revoked = uuid.uuid4()    # revoked_at = now - 8d -> DELETE
    sess_old_expired = uuid.uuid4()    # expires_at = now - 9d, revoked_at=None -> DELETE

    # Rate-limit bucket keys (3 cases: 2 expired, 1 active)
    bk_exp_1 = f"test_hk_{tag}:exp1"
    bk_exp_2 = f"test_hk_{tag}:exp2"
    bk_active = f"test_hk_{tag}:active"

    protected_tables = (
        "users",
        "report_evidence",
        "report_approvals",
        "market_sentiment_snapshots",
        "onchain_activity_snapshots",
        "user_alert_deliveries",
        "user_alert_acknowledgements",
    )

    try:
        # Seed test user + challenges + sessions + rate-limit buckets
        async with mig_sf() as msession:
            await msession.execute(
                text(
                    "INSERT INTO users (id, wallet_address, role, display_label, is_active) "
                    "VALUES (:id, :w, 'subscriber', 'HK Test User', true)"
                ),
                {"id": test_user_id, "w": test_wallet},
            )
            msession.add_all(
                [
                    AdminAuthChallenge(
                        id=ch_old_expired,
                        nonce=f"hk_n1_{tag}",
                        wallet_address=test_wallet,
                        domain="localhost",
                        origin="http://localhost:3000",
                        message="m",
                        issued_at=now_ref - timedelta(hours=26),
                        expires_at=now_ref - timedelta(hours=25),
                    ),
                    AdminAuthChallenge(
                        id=ch_recent_expired,
                        nonce=f"hk_n2_{tag}",
                        wallet_address=test_wallet,
                        domain="localhost",
                        origin="http://localhost:3000",
                        message="m",
                        issued_at=now_ref - timedelta(hours=13),
                        expires_at=now_ref - timedelta(hours=12),
                    ),
                    AdminAuthChallenge(
                        id=ch_old_consumed,
                        nonce=f"hk_n3_{tag}",
                        wallet_address=test_wallet,
                        domain="localhost",
                        origin="http://localhost:3000",
                        message="m",
                        issued_at=now_ref - timedelta(hours=27),
                        expires_at=now_ref - timedelta(hours=26, minutes=55),
                        consumed_at=now_ref - timedelta(hours=26),
                    ),
                    AdminAuthChallenge(
                        id=ch_recent_consumed,
                        nonce=f"hk_n4_{tag}",
                        wallet_address=test_wallet,
                        domain="localhost",
                        origin="http://localhost:3000",
                        message="m",
                        issued_at=now_ref - timedelta(hours=7),
                        expires_at=now_ref - timedelta(hours=6, minutes=55),
                        consumed_at=now_ref - timedelta(hours=6),
                    ),
                    AdminAuthChallenge(
                        id=ch_active,
                        nonce=f"hk_n5_{tag}",
                        wallet_address=test_wallet,
                        domain="localhost",
                        origin="http://localhost:3000",
                        message="m",
                        issued_at=now_ref - timedelta(minutes=1),
                        expires_at=now_ref + timedelta(minutes=5),
                    ),
                    AdminAuthSession(
                        id=sess_active,
                        user_id=test_user_id,
                        token_hash=f"hk_th1_{tag}",
                        csrf_token=f"hk_csrf1_{tag}",
                        wallet_address=test_wallet,
                        issued_at=now_ref - timedelta(hours=1),
                        expires_at=now_ref + timedelta(hours=6),
                    ),
                    AdminAuthSession(
                        id=sess_recent_revoked,
                        user_id=test_user_id,
                        token_hash=f"hk_th2_{tag}",
                        csrf_token=f"hk_csrf2_{tag}",
                        wallet_address=test_wallet,
                        issued_at=now_ref - timedelta(days=3),
                        expires_at=now_ref - timedelta(days=2, hours=12),
                        revoked_at=now_ref - timedelta(days=2),
                    ),
                    AdminAuthSession(
                        id=sess_old_revoked,
                        user_id=test_user_id,
                        token_hash=f"hk_th3_{tag}",
                        csrf_token=f"hk_csrf3_{tag}",
                        wallet_address=test_wallet,
                        issued_at=now_ref - timedelta(days=9),
                        expires_at=now_ref - timedelta(days=8, hours=12),
                        revoked_at=now_ref - timedelta(days=8),
                    ),
                    AdminAuthSession(
                        id=sess_old_expired,
                        user_id=test_user_id,
                        token_hash=f"hk_th4_{tag}",
                        csrf_token=f"hk_csrf4_{tag}",
                        wallet_address=test_wallet,
                        issued_at=now_ref - timedelta(days=10),
                        expires_at=now_ref - timedelta(days=9),
                    ),
                    ApiRateLimitBucket(
                        bucket_key=bk_exp_1,
                        window_start=now_ref - timedelta(minutes=10),
                        window_expires_at=now_ref - timedelta(minutes=9),
                        request_count=3,
                    ),
                    ApiRateLimitBucket(
                        bucket_key=bk_exp_2,
                        window_start=now_ref - timedelta(minutes=5),
                        window_expires_at=now_ref - timedelta(minutes=4),
                        request_count=2,
                    ),
                    ApiRateLimitBucket(
                        bucket_key=bk_active,
                        window_start=now_ref - timedelta(seconds=10),
                        window_expires_at=now_ref + timedelta(seconds=50),
                        request_count=1,
                    ),
                ]
            )
            await msession.commit()

        # Snapshot protected business table counts before housekeeping
        async with app_sf() as s:
            before_counts = {}
            for tbl in protected_tables:
                before_counts[tbl] = int(
                    (await s.execute(text(f"SELECT COUNT(*) FROM {tbl}"))).scalar_one()
                )

        # 1. Batch-limited run (batch_size=1) -> respects batch limit & reports partial/has_more
        res_batch1 = await run_housekeeping_stage(
            app_sf,
            as_of=now_ref,
            batch_size=1,
            force=True,
        )
        assert res_batch1.status == "partial"
        assert res_batch1.has_more is True
        assert res_batch1.challenges_deleted <= 1
        assert res_batch1.sessions_deleted <= 1
        assert res_batch1.rate_limit_buckets_deleted <= 1

        # 2. Drain remaining eligible rows with normal batch_size=1000
        res_drain = await run_housekeeping_stage(
            app_sf,
            as_of=now_ref,
            batch_size=1000,
            force=True,
        )
        assert res_drain.status == "completed"
        assert res_drain.has_more is False
        assert res_drain.errors == ()

        # 3. Verify exact retention outcomes for every seeded record
        async with app_sf() as check_s:
            # Challenges
            assert await check_s.get(AdminAuthChallenge, ch_old_expired) is None
            assert await check_s.get(AdminAuthChallenge, ch_old_consumed) is None
            assert await check_s.get(AdminAuthChallenge, ch_recent_expired) is not None
            assert await check_s.get(AdminAuthChallenge, ch_recent_consumed) is not None
            assert await check_s.get(AdminAuthChallenge, ch_active) is not None

            # Sessions
            assert await check_s.get(AdminAuthSession, sess_old_revoked) is None
            assert await check_s.get(AdminAuthSession, sess_old_expired) is None
            assert await check_s.get(AdminAuthSession, sess_active) is not None
            assert await check_s.get(AdminAuthSession, sess_recent_revoked) is not None

            # Rate-limit buckets
            remaining_bks = (
                await check_s.execute(
                    text("SELECT bucket_key FROM api_rate_limit_buckets WHERE bucket_key = ANY(:bks)"),
                    {"bks": [bk_exp_1, bk_exp_2, bk_active]},
                )
            ).scalars().all()
            assert list(remaining_bks) == [bk_active]

            # Protected business tables completely untouched
            for tbl in protected_tables:
                after_cnt = int(
                    (await check_s.execute(text(f"SELECT COUNT(*) FROM {tbl}"))).scalar_one()
                )
                assert after_cnt == before_counts[tbl], f"Table {tbl} count changed!"

        # 4. Idempotent repeat -> 0 rows deleted
        res_repeat = await run_housekeeping_stage(
            app_sf,
            as_of=now_ref,
            batch_size=1000,
            force=True,
        )
        assert res_repeat.status == "completed"
        assert res_repeat.challenges_deleted == 0
        assert res_repeat.sessions_deleted == 0
        assert res_repeat.rate_limit_buckets_deleted == 0

    finally:
        async with mig_sf() as msession:
            await msession.execute(
                text("DELETE FROM api_rate_limit_buckets WHERE bucket_key = ANY(:bks)"),
                {"bks": [bk_exp_1, bk_exp_2, bk_active]},
            )
            await msession.execute(
                text("DELETE FROM admin_auth_sessions WHERE user_id = :uid"),
                {"uid": test_user_id},
            )
            await msession.execute(
                text("DELETE FROM admin_auth_challenges WHERE wallet_address = :w"),
                {"w": test_wallet},
            )
            await msession.execute(
                text("DELETE FROM users WHERE id = :uid"),
                {"uid": test_user_id},
            )
            await msession.commit()
        await app_engine.dispose()
        await mig_engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_7_c2_pipeline_failure_isolation_cadence_and_retry() -> None:
    """Verify failed housekeeping is isolated from pipeline status, recorded in metadata_json,
    retried on the next cycle, and skipped once a completed run occurs within 6 hours."""
    app_engine, mig_engine = await _require_live_engines()
    app_sf = create_session_factory(app_engine)
    mig_sf = create_session_factory(mig_engine)
    created_run_ids: list[uuid.UUID] = []

    # Isolated far-future timestamp so cadence checks never collide with live pipeline_runs.
    t_base = datetime(2027, 6, 1, 12, 0, 0, tzinfo=timezone.utc)

    async def _failing_hk(_sf, *, as_of: datetime) -> HousekeepingStageSummary:
        raise RuntimeError("simulated_housekeeping_failure")

    async def _succeeding_hk(_sf, *, as_of: datetime) -> HousekeepingStageSummary:
        return HousekeepingStageSummary(
            status="completed",
            ran_at=as_of,
            challenges_deleted=0,
            sessions_deleted=0,
            rate_limit_buckets_deleted=0,
            duration_ms=2,
        )

    try:
        dummy_ctx = IngestionContext(
            session_factory=app_sf,
            watchlist=None,  # type: ignore[arg-type]
        )

        # 1. Cycle 1: housekeeping raises -> isolated, pipeline does NOT fail, metadata records failed
        r1 = await run_pipeline_once(
            app_engine,
            app_sf,
            dummy_ctx,
            pipeline_name=f"test_v27_c2_hk_{uuid.uuid4().hex[:8]}",
            schedule=(),
            job_registry={},
            alerts_fn=None,
            metrics_fn=None,
            subscriber_research_fn=None,
            housekeeping_fn=_failing_hk,
            now_fn=lambda: t_base,
            lock_key=9_270_002,
        )
        assert r1.pipeline_run_id is not None
        created_run_ids.append(r1.pipeline_run_id)
        assert r1.status != "failed"
        assert r1.housekeeping_summary is not None
        assert r1.housekeeping_summary.status == "failed"
        assert any("simulated_housekeeping_failure" in e for e in r1.housekeeping_summary.errors)

        # Failed run MUST still leave housekeeping due for immediate retry on next cycle
        async with app_sf() as s:
            assert await is_housekeeping_due(s, now_utc=t_base + timedelta(minutes=15)) is True

        # 2. Cycle 2 (15m later): retries and succeeds -> recorded as completed
        r2 = await run_pipeline_once(
            app_engine,
            app_sf,
            dummy_ctx,
            pipeline_name=f"test_v27_c2_hk_{uuid.uuid4().hex[:8]}",
            schedule=(),
            job_registry={},
            alerts_fn=None,
            metrics_fn=None,
            subscriber_research_fn=None,
            housekeeping_fn=_succeeding_hk,
            now_fn=lambda: t_base + timedelta(minutes=15),
            lock_key=9_270_002,
        )
        assert r2.pipeline_run_id is not None
        created_run_ids.append(r2.pipeline_run_id)
        assert r2.housekeeping_summary is not None
        assert r2.housekeeping_summary.status == "completed"

        # 3. Cycle 3 (30m later, within 6h cadence): real run_housekeeping_stage skips cleanly
        r3 = await run_pipeline_once(
            app_engine,
            app_sf,
            dummy_ctx,
            pipeline_name=f"test_v27_c2_hk_{uuid.uuid4().hex[:8]}",
            schedule=(),
            job_registry={},
            alerts_fn=None,
            metrics_fn=None,
            subscriber_research_fn=None,
            housekeeping_fn=run_housekeeping_stage,
            now_fn=lambda: t_base + timedelta(minutes=30),
            lock_key=9_270_002,
        )
        assert r3.pipeline_run_id is not None
        created_run_ids.append(r3.pipeline_run_id)
        assert r3.housekeeping_summary is not None
        assert r3.housekeeping_summary.status == "skipped_not_due"

    finally:
        if created_run_ids:
            async with mig_sf() as msession:
                await msession.execute(
                    text("DELETE FROM pipeline_runs WHERE id = ANY(:rids)"),
                    {"rids": created_run_ids},
                )
                await msession.commit()
        await app_engine.dispose()
        await mig_engine.dispose()
