"""Focused V2.7-C3 security, observability, and end-to-end validation tests.

Verifies:
- Finding 1 fix: private subscriber reports cannot be read, listed, reviewed, or published
  to Telegram via admin `/api/v1/reports/*` endpoints.
- Finding 2 fix: strict API security headers (`Referrer-Policy`, `CSP`, `X-Frame-Options`,
  `X-Content-Type-Options`, `Permissions-Policy`) on all API responses.
- Finding 3 fix: privacy-safe structured logging on rate-limit rejections (zero raw wallet,
  IP, or bucket key logged).
- V2.6–V2.7 operational telemetry in `collect_operational_status()` and `format_operational_report()`.
"""

from datetime import datetime, timezone
import logging
import uuid

import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy import text

from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.ingestion.monitoring import (
    collect_operational_status,
    format_operational_report,
)
from backend.main import create_app
from backend.models.intelligence import AiReport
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


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_7_c3_security_headers_private_report_admin_isolation_and_observability(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app_engine, mig_engine = await _require_live_engines()
    app_sf = create_session_factory(app_engine)
    mig_sf = create_session_factory(mig_engine)

    test_settings, admin_priv, admin_wallet = build_test_admin_settings(
        database_url=SecretStr(_get_live_app_url() or ""),
        telegram_bot_token=SecretStr("123456:test-telegram-token-never-called"),
        telegram_channel_chat_id="@smip_test_channel",
        smip_rate_limit_auth_challenge_wallet_per_min=1,
    )
    sub_priv, sub_wallet = generate_test_solana_keypair()
    created_wallets = [admin_wallet, sub_wallet]
    private_report_id = uuid.uuid4()

    try:
        app = create_app(engine=app_engine, settings=test_settings)
        app.state.engine = app_engine
        app.state.session_factory = app_sf
        app.state.settings = test_settings
        transport = httpx.ASGITransport(app=app)

        async with (
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as admin_client,
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as sub_client,
        ):
            # 1. Verify strict security headers on public & health responses
            h_resp = await admin_client.get("/health")
            assert h_resp.status_code == 200
            assert h_resp.headers["x-content-type-options"] == "nosniff"
            assert h_resp.headers["x-frame-options"] == "DENY"
            assert h_resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"
            assert "frame-ancestors 'none'" in h_resp.headers["content-security-policy"]

            # 2. Authenticate admin & create subscriber
            admin_csrf = await authenticate_admin_client(
                admin_client, priv_key=admin_priv, wallet_address=admin_wallet
            )
            admin_headers = {"Origin": TEST_ORIGIN, "X-CSRF-Token": admin_csrf}
            sub_resp = await admin_client.post(
                "/api/v1/admin/users",
                json={"wallet_address": sub_wallet, "display_label": "C3 Sub"},
                headers=admin_headers,
            )
            assert sub_resp.status_code == 201
            sub_uid = uuid.UUID(sub_resp.json()["id"])

            # Seed an approved private report owned by the subscriber
            async with mig_sf() as msession:
                msession.add(
                    AiReport(
                        id=private_report_id,
                        scope_type="ecosystem",
                        owner_user_id=sub_uid,
                        status="approved",
                        report_type="onchain_activity",
                        visibility="private",
                        publication_status="unpublished",
                        validation_status="passed",
                        title="Subscriber Confidential Brief",
                        report_json={"title": "Subscriber Confidential Brief"},
                        model_name="gemini-stub",
                        prompt_version="v2-test",
                        trigger_key=f"sub_req:{private_report_id}",
                        generated_at=datetime.now(timezone.utc),
                    )
                )
                await msession.commit()

            # 3. Finding 1 verification: Admin CANNOT list, read, review, or Telegram-publish
            #    a subscriber's private report through /api/v1/reports/*
            admin_list = (await admin_client.get("/api/v1/reports")).json()["items"]
            assert str(private_report_id) not in [r["id"] for r in admin_list]
            assert (
                await admin_client.get("/api/v1/reports?visibility=private")
            ).json()["items"] == []
            assert (
                await admin_client.get(f"/api/v1/reports/{private_report_id}")
            ).status_code == 404
            assert (
                await admin_client.post(
                    f"/api/v1/reports/{private_report_id}/submit-for-review",
                    headers=admin_headers,
                )
            ).status_code == 404
            assert (
                await admin_client.post(
                    f"/api/v1/reports/{private_report_id}/publish/telegram",
                    json={"destination": "channel"},
                    headers=admin_headers,
                )
            ).status_code == 409

            # 4. Subscriber CAN still access their own private report via /api/v1/workspace/reports/{id}
            ch = (
                await sub_client.post(
                    "/api/v1/auth/challenge",
                    json={"wallet_address": sub_wallet},
                    headers={"Origin": TEST_ORIGIN},
                )
            ).json()
            sig = sign_message_b58(sub_priv, ch["message"])
            ver = await sub_client.post(
                "/api/v1/auth/verify",
                json={
                    "challenge_id": ch["challenge_id"],
                    "wallet_address": sub_wallet,
                    "signature": sig,
                },
                headers={"Origin": TEST_ORIGIN},
            )
            assert ver.status_code == 200
            own_rep = await sub_client.get(f"/api/v1/workspace/reports/{private_report_id}")
            assert own_rep.status_code == 200
            assert own_rep.json()["id"] == str(private_report_id)

            # 5. Finding 3 verification: Rate-limit rejection logs scope without leaking wallet or IP
            with caplog.at_level(logging.WARNING, logger="backend.api.rate_limit"):
                rl_429 = await sub_client.post(
                    "/api/v1/auth/challenge",
                    json={"wallet_address": sub_wallet},
                    headers={"Origin": TEST_ORIGIN},
                )
            assert rl_429.status_code == 429
            rl_logs = [rec.getMessage() for rec in caplog.records if "rate_limit_rejected" in rec.getMessage()]
            assert len(rl_logs) >= 1
            assert all(sub_wallet not in msg for msg in rl_logs)
            assert all("127.0.0.1" not in msg for msg in rl_logs)

        # 6. Observability: collect_operational_status & format_operational_report include V2.6-V2.7 telemetry
        op_report = await collect_operational_status(app_sf)
        formatted = "\n".join(format_operational_report(op_report))
        assert "shared_gemini_attempts_today_utc:" in formatted
        assert "subscriber_research_queue:" in formatted
        assert "housekeeping:" in formatted

    finally:
        async with mig_sf() as msession:
            await msession.execute(
                text("DELETE FROM ai_reports WHERE id = :rid"),
                {"rid": private_report_id},
            )
            user_rows = (
                await msession.execute(
                    text("SELECT id FROM users WHERE wallet_address = ANY(:wallets)"),
                    {"wallets": created_wallets},
                )
            ).scalars().all()
            if user_rows:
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
            await msession.commit()
        await app_engine.dispose()
        await mig_engine.dispose()
