"""Offline and PostgreSQL integration tests for Phase 4.1 multi-destination Telegram publishing.

All Telegram Bot API calls are mocked via httpx.MockTransport — zero real
messages are ever sent to Telegram during automated tests.
"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import uuid
import httpx
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.api.deps import require_admin_session
from backend.api.schemas import ReportPublicationOut
from backend.auth.service import AdminSessionContext
from backend.config import DatabaseSettings, get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url, create_session_factory
from backend.main import create_app
from backend.models.auth import AdminAuthChallenge, AdminAuthSession
from backend.models.intelligence import AiReport, ReportApproval, ReportPublication
from backend.publishing import (
    TELEGRAM_MAX_MESSAGE_LENGTH,
    TelegramAmbiguousTimeoutError,
    TelegramConfigurationError,
    TelegramPublishError,
    TelegramPublisher,
    format_report_for_telegram,
)
from backend.tests.auth_helpers import authenticate_admin_client, build_test_admin_settings

FAKE_BOT_TOKEN = "999999:SUPER_SECRET_BOT_TOKEN_XYZ"
FAKE_CHANNEL_CHAT_ID = "-1001234567890"
FAKE_PRIVATE_CHAT_ID = "7778889990"
T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=timezone.utc)


def _settings_with_telegram(
    *,
    token: str | None = FAKE_BOT_TOKEN,
    channel_chat_id: str | None = FAKE_CHANNEL_CHAT_ID,
    private_chat_id: str | None = FAKE_PRIVATE_CHAT_ID,
) -> DatabaseSettings:
    return DatabaseSettings(
        _env_file=None,
        telegram_bot_token=token,  # type: ignore[arg-type]
        telegram_channel_chat_id=channel_chat_id,
        telegram_private_chat_id=private_chat_id,  # type: ignore[arg-type]
    )


def _sample_report(*, status: str = "approved", long_summary: bool = False) -> AiReport:
    summary = (
        ("SOL market snapshot <test> & analysis. " * 200)
        if long_summary
        else "SOL market snapshot <test> & calm trading."
    )
    return AiReport(
        scope_type="market",
        asset_id=None,
        pool_id=None,
        status=status,
        title="Solana Market Brief <Q4 & Review>",
        report_json={
            "title": "Solana Market Brief <Q4 & Review>",
            "scope": "market",
            "report_freshness": "historical_stale",
            "as_of": T0.isoformat(),
            "generated_at": T0.isoformat(),
            "confidence": "low",
            "executive_summary": summary,
            "key_observations": [
                {
                    "statement": "Aggregated SOL price was $62.42 in the snapshot.",
                    "classification": "fact",
                    "evidence_ids": ["EV-001"],
                },
                {
                    "statement": "Model interpretation should not appear under measured facts.",
                    "classification": "interpretation",
                    "evidence_ids": ["EV-001"],
                },
            ],
            "limitations": ["Historical snapshot window; watchlist limited to SOL & USDC."],
        },
        model_name="gemini-3.8-flash",
        prompt_version="smip-report-v1.2",
        generated_at=T0,
        updated_at=T0,
    )


def test_format_report_for_telegram_escapes_html_and_respects_length_limit() -> None:
    report = _sample_report()
    msg = format_report_for_telegram(report)
    assert "&lt;Q4 &amp; Review&gt;" in msg
    assert "Aggregated SOL price was $62.42" in msg
    assert "Model interpretation should not appear" not in msg
    assert "historical snapshot data" in msg.lower()
    assert len(msg) <= TELEGRAM_MAX_MESSAGE_LENGTH

    long_msg = format_report_for_telegram(_sample_report(long_summary=True))
    assert len(long_msg) <= TELEGRAM_MAX_MESSAGE_LENGTH
    assert "truncated to Telegram 4096-character limit" in long_msg


def test_legacy_external_ref_sanitization_strips_chat_id() -> None:
    out = ReportPublicationOut(
        id=uuid.uuid4(),
        report_id=uuid.uuid4(),
        channel="telegram",
        destination="channel",
        status="published",
        external_ref=f"telegram:{FAKE_CHANNEL_CHAT_ID}:555",
        published_at=T0,
        error_message=None,
        created_at=T0,
    )
    assert out.external_ref == "telegram:msg:555"
    assert FAKE_CHANNEL_CHAT_ID not in (out.external_ref or "")


@pytest.mark.asyncio
async def test_telegram_publisher_independent_destination_config_validation() -> None:
    no_token = TelegramPublisher(
        _settings_with_telegram(token=None, channel_chat_id=FAKE_CHANNEL_CHAT_ID, private_chat_id=FAKE_PRIVATE_CHAT_ID)
    )
    with pytest.raises(TelegramConfigurationError, match="TELEGRAM_BOT_TOKEN"):
        await no_token.send_message("hello", destination="channel")

    channel_only = TelegramPublisher(
        _settings_with_telegram(token=FAKE_BOT_TOKEN, channel_chat_id=FAKE_CHANNEL_CHAT_ID, private_chat_id=None)
    )
    with pytest.raises(TelegramConfigurationError, match="TELEGRAM_PRIVATE_CHAT_ID"):
        await channel_only.send_message("hello", destination="private_chat")

    private_only = TelegramPublisher(
        _settings_with_telegram(token=FAKE_BOT_TOKEN, channel_chat_id=None, private_chat_id=FAKE_PRIVATE_CHAT_ID)
    )
    with pytest.raises(TelegramConfigurationError, match="TELEGRAM_CHANNEL_CHAT_ID"):
        await private_only.send_message("hello", destination="channel")


@pytest.mark.asyncio
async def test_telegram_publisher_success_failure_timeout_and_secret_scrubbing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    settings = _settings_with_telegram()
    seen_chat_ids: list[str] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.scheme == "https"
        assert request.url.path.endswith("/sendMessage")
        body = json.loads(request.content.decode("utf-8"))
        seen_chat_ids.append(str(body["chat_id"]))
        return httpx.Response(
            200,
            json={"ok": True, "result": {"message_id": 4242 if len(seen_chat_ids) == 1 else 4243}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        pub = TelegramPublisher(settings, http_client=client)
        ch_res = await pub.send_message("Channel brief", destination="channel")
        assert ch_res.external_ref == "telegram:channel:msg:4242"
        assert FAKE_CHANNEL_CHAT_ID not in ch_res.external_ref

        priv_res = await pub.send_message("Private brief", destination="private_chat")
        assert priv_res.external_ref == "telegram:private_chat:msg:4243"
        assert FAKE_PRIVATE_CHAT_ID not in priv_res.external_ref

    assert seen_chat_ids == [FAKE_CHANNEL_CHAT_ID, FAKE_PRIVATE_CHAT_ID]

    # API failure echoing both token and private chat ID -> both must be redacted
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "ok": False,
                "description": f"Bad Request for bot {FAKE_BOT_TOKEN} chat {FAKE_PRIVATE_CHAT_ID}",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as client:
        pub = TelegramPublisher(settings, http_client=client)
        with pytest.raises(TelegramPublishError) as exc_info:
            await pub.send_message("Test brief", destination="private_chat")
        assert FAKE_BOT_TOKEN not in str(exc_info.value)
        assert FAKE_PRIVATE_CHAT_ID not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)

    # Timeout -> single attempt, no blind retry, secrets absent
    call_count = 0

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        raise httpx.ReadTimeout(
            f"Timed out calling https://api.telegram.org/bot{FAKE_BOT_TOKEN}/sendMessage"
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        pub = TelegramPublisher(settings, http_client=client)
        with pytest.raises(TelegramAmbiguousTimeoutError) as exc_info:
            await pub.send_message("Test brief", destination="private_chat")
        assert call_count == 1
        assert FAKE_BOT_TOKEN not in str(exc_info.value)
        assert FAKE_PRIVATE_CHAT_ID not in str(exc_info.value)

    for record in caplog.records:
        msg = record.getMessage()
        assert FAKE_BOT_TOKEN not in msg
        assert FAKE_PRIVATE_CHAT_ID not in msg


@pytest.mark.asyncio
async def test_telegram_status_and_unconfigured_destination_api_never_expose_secrets() -> None:
    cfg = _settings_with_telegram(
        token=FAKE_BOT_TOKEN,
        channel_chat_id=FAKE_CHANNEL_CHAT_ID,
        private_chat_id=None,
    )
    app = create_app(settings=cfg)

    class _NoopSessionFactory:
        def __call__(self):
            raise AssertionError("Should fail destination config check before touching DB")

    app.state.session_factory = _NoopSessionFactory()

    # Unauthenticated caller is denied before any secret or destination check runs
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as unauth_client:
        assert (await unauth_client.get("/api/v1/reports/publishing/telegram/status")).status_code == 401
        assert (
            await unauth_client.post(
                f"/api/v1/reports/{uuid.uuid4()}/publish/telegram",
                json={"destination": "private_chat"},
            )
        ).status_code == 401

    app.dependency_overrides[require_admin_session] = lambda: AdminSessionContext(
        session_id=uuid.uuid4(),
        wallet_address="OfflineTestAdminWallet111111111111111111111111",
        csrf_token="offline-test-csrf",
        issued_at=T0,
        expires_at=T0 + timedelta(hours=12),
    )

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        status_res = await client.get("/api/v1/reports/publishing/telegram/status")
        assert status_res.status_code == 200
        assert status_res.headers.get("cache-control") == "no-store"
        assert status_res.json() == {
            "channel": "telegram",
            "configured": True,
            "bot_token_configured": True,
            "destination_configured": True,
            "channel_configured": True,
            "private_chat_configured": False,
        }
        assert FAKE_BOT_TOKEN not in status_res.text
        assert FAKE_CHANNEL_CHAT_ID not in status_res.text

        # Unconfigured private_chat rejected with 503 independently of channel
        pub_res = await client.post(
            f"/api/v1/reports/{uuid.uuid4()}/publish/telegram",
            json={"destination": "private_chat"},
        )
        assert pub_res.status_code == 503
        assert pub_res.headers.get("cache-control") == "no-store"
        assert FAKE_BOT_TOKEN not in pub_res.text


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
async def test_pg_multi_destination_telegram_publishing_lifecycle_and_isolation() -> None:
    """Verify channel + private_chat independence, retries, timeouts, and secret hygiene on PostgreSQL."""
    engine = await _require_live_engine()
    settings, admin_priv, admin_wallet = build_test_admin_settings(
        database_url=get_database_settings().database_url,
        telegram_bot_token=FAKE_BOT_TOKEN,
        telegram_channel_chat_id=FAKE_CHANNEL_CHAT_ID,
        telegram_private_chat_id=FAKE_PRIVATE_CHAT_ID,
    )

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
                draft_rep = _sample_report(status="draft")
                in_review_rep = _sample_report(status="in_review")
                rejected_rep = _sample_report(status="rejected")
                rep_ch_first = _sample_report(status="approved")
                rep_priv_first = _sample_report(status="approved")
                rep_retry = _sample_report(status="approved")
                rep_timeout = _sample_report(status="approved")
                session.add_all(
                    [
                        draft_rep,
                        in_review_rep,
                        rejected_rep,
                        rep_ch_first,
                        rep_priv_first,
                        rep_retry,
                        rep_timeout,
                    ]
                )
                await session.commit()

            app = create_app(engine=engine, settings=settings)
            app.state.engine = engine
            app.state.session_factory = scoped_factory

            msg_counter = 100

            def ok_handler(req: httpx.Request) -> httpx.Response:
                nonlocal msg_counter
                msg_counter += 1
                return httpx.Response(200, json={"ok": True, "result": {"message_id": msg_counter}})

            async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as ok_http:
                app.state.telegram_publisher = TelegramPublisher(settings, http_client=ok_http)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as client:
                    # Verify unauthenticated denial before admin login
                    assert (
                        await client.post(
                            f"/api/v1/reports/{rep_ch_first.id}/publish/telegram",
                            json={"destination": "channel"},
                        )
                    ).status_code == 401

                    await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)

                    # 1. Draft, in_review, and rejected reports cannot be published to either destination
                    for bad_rep in (draft_rep, in_review_rep, rejected_rep):
                        for dest in ("channel", "private_chat"):
                            res = await client.post(
                                f"/api/v1/reports/{bad_rep.id}/publish/telegram",
                                json={"destination": dest},
                            )
                            assert res.status_code == 409

                    # 2. Channel first -> report becomes 'published' -> private_chat still allowed!
                    ch1 = await client.post(
                        f"/api/v1/reports/{rep_ch_first.id}/publish/telegram",
                        json={"destination": "channel"},
                    )
                    assert ch1.status_code == 200
                    assert FAKE_BOT_TOKEN not in ch1.text
                    assert FAKE_CHANNEL_CHAT_ID not in ch1.text
                    assert ch1.json()["report"]["status"] == "published"
                    assert ch1.json()["publication"]["destination"] == "channel"
                    assert ch1.json()["publication"]["external_ref"].startswith("telegram:channel:msg:")

                    # Duplicate channel rejected (409)
                    ch1_dup = await client.post(
                        f"/api/v1/reports/{rep_ch_first.id}/publish/telegram",
                        json={"destination": "channel"},
                    )
                    assert ch1_dup.status_code == 409

                    # Private chat on same already-published report succeeds!
                    priv1 = await client.post(
                        f"/api/v1/reports/{rep_ch_first.id}/publish/telegram",
                        json={"destination": "private_chat"},
                    )
                    assert priv1.status_code == 200
                    assert FAKE_PRIVATE_CHAT_ID not in priv1.text
                    assert priv1.json()["report"]["status"] == "published"
                    assert priv1.json()["publication"]["destination"] == "private_chat"
                    assert len(priv1.json()["report"]["publications"]) == 2

                    # Duplicate private_chat rejected (409)
                    priv1_dup = await client.post(
                        f"/api/v1/reports/{rep_ch_first.id}/publish/telegram",
                        json={"destination": "private_chat"},
                    )
                    assert priv1_dup.status_code == 409

                    # 3. Private chat first -> channel still allowed afterwards!
                    priv2 = await client.post(
                        f"/api/v1/reports/{rep_priv_first.id}/publish/telegram",
                        json={"destination": "private_chat"},
                    )
                    assert priv2.status_code == 200
                    assert priv2.json()["report"]["status"] == "published"

                    ch2 = await client.post(
                        f"/api/v1/reports/{rep_priv_first.id}/publish/telegram",
                        json={"destination": "channel"},
                    )
                    assert ch2.status_code == 200
                    assert ch2.json()["report"]["status"] == "published"
                    assert len(ch2.json()["report"]["publications"]) == 2

            # 4. Failure on private_chat does NOT undo successful channel publication, and failed attempt CAN be retried
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(
                        400, json={"ok": False, "description": f"error {FAKE_PRIVATE_CHAT_ID}"}
                    )
                )
            ) as fail_http:
                app.state.telegram_publisher = TelegramPublisher(settings, http_client=fail_http)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as client:
                    await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)
                    # First succeed on channel (via ok_http below) then fail on private_chat
                    fail_res = await client.post(
                        f"/api/v1/reports/{rep_retry.id}/publish/telegram",
                        json={"destination": "private_chat"},
                    )
                    assert fail_res.status_code == 502
                    assert FAKE_PRIVATE_CHAT_ID not in fail_res.text

            # Now retry private_chat after failure -> succeeds! And channel succeeds independently.
            async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as ok_http:
                app.state.telegram_publisher = TelegramPublisher(settings, http_client=ok_http)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as client:
                    await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)
                    retry_ok = await client.post(
                        f"/api/v1/reports/{rep_retry.id}/publish/telegram",
                        json={"destination": "private_chat"},
                    )
                    assert retry_ok.status_code == 200
                    assert retry_ok.json()["report"]["status"] == "published"
                    assert len(retry_ok.json()["report"]["publications"]) == 2  # failed + published

            # Failure on channel after private_chat already succeeded must NOT revert report status from 'published'
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(500, json={"ok": False, "description": "upstream error"})
                )
            ) as fail_http:
                app.state.telegram_publisher = TelegramPublisher(settings, http_client=fail_http)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as client:
                    await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)
                    ch_fail = await client.post(
                        f"/api/v1/reports/{rep_retry.id}/publish/telegram",
                        json={"destination": "channel"},
                    )
                    assert ch_fail.status_code == 502
                    detail = (await client.get(f"/api/v1/reports/{rep_retry.id}")).json()
                    assert detail["status"] == "published"  # Preserved!

            # 5. Ambiguous timeout on channel remains 'pending' (504 -> 409 on retry), but private_chat is NOT blocked!
            def _raise_timeout(req: httpx.Request) -> httpx.Response:
                raise httpx.ReadTimeout("timeout")

            async with httpx.AsyncClient(transport=httpx.MockTransport(_raise_timeout)) as timeout_http:
                app.state.telegram_publisher = TelegramPublisher(settings, http_client=timeout_http)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as client:
                    await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)
                    to_res = await client.post(
                        f"/api/v1/reports/{rep_timeout.id}/publish/telegram",
                        json={"destination": "channel"},
                    )
                    assert to_res.status_code == 504
                    assert (
                        await client.post(
                            f"/api/v1/reports/{rep_timeout.id}/publish/telegram",
                            json={"destination": "channel"},
                        )
                    ).status_code == 409

            async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as ok_http:
                app.state.telegram_publisher = TelegramPublisher(settings, http_client=ok_http)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as client:
                    await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)
                    priv_after_ch_timeout = await client.post(
                        f"/api/v1/reports/{rep_timeout.id}/publish/telegram",
                        json={"destination": "private_chat"},
                    )
                    assert priv_after_ch_timeout.status_code == 200

            # Verify approval history was never modified by publishing
            async with scoped_factory() as session:
                app_count = await session.scalar(
                    select(func.count())
                    .select_from(ReportApproval)
                    .where(ReportApproval.report_id == rep_ch_first.id)
                )
                assert app_count == 0

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_concurrent_same_destination_publish_prevented() -> None:
    """Two concurrent requests targeting the same destination produce exactly [200, 409]."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    settings, admin_priv, admin_wallet = build_test_admin_settings(
        database_url=get_database_settings().database_url,
        telegram_bot_token=FAKE_BOT_TOKEN,
        telegram_channel_chat_id=FAKE_CHANNEL_CHAT_ID,
        telegram_private_chat_id=FAKE_PRIVATE_CHAT_ID,
    )
    report_id: uuid.UUID | None = None

    try:
        async with session_factory() as session:
            rep = _sample_report(status="approved")
            session.add(rep)
            await session.commit()
            report_id = rep.id

        app = create_app(engine=engine, settings=settings)
        app.state.engine = engine
        app.state.session_factory = session_factory

        send_calls = 0

        def slow_ok_handler(req: httpx.Request) -> httpx.Response:
            nonlocal send_calls
            send_calls += 1
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 900 + send_calls}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(slow_ok_handler)) as mock_http:
            app.state.telegram_publisher = TelegramPublisher(settings, http_client=mock_http)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
            ) as client:
                await authenticate_admin_client(client, priv_key=admin_priv, wallet_address=admin_wallet)
                r1, r2 = await asyncio.gather(
                    client.post(
                        f"/api/v1/reports/{report_id}/publish/telegram",
                        json={"destination": "private_chat"},
                    ),
                    client.post(
                        f"/api/v1/reports/{report_id}/publish/telegram",
                        json={"destination": "private_chat"},
                    ),
                )
        assert sorted([r1.status_code, r2.status_code]) == [200, 409]
        assert send_calls == 1
    finally:
        async with session_factory() as cleanup:
            if report_id is not None:
                await cleanup.execute(delete(ReportPublication).where(ReportPublication.report_id == report_id))
                await cleanup.execute(delete(AiReport).where(AiReport.id == report_id))
            await cleanup.execute(
                delete(AdminAuthSession).where(AdminAuthSession.wallet_address == admin_wallet)
            )
            await cleanup.execute(
                delete(AdminAuthChallenge).where(AdminAuthChallenge.wallet_address == admin_wallet)
            )
            await cleanup.commit()
        await engine.dispose()
