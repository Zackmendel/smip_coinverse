"""Offline and PostgreSQL integration tests for Phase 4 Telegram publishing.

All Telegram Bot API calls are mocked via httpx.MockTransport — zero real
messages are ever sent to Telegram during automated tests.
"""

from datetime import datetime, timezone
import logging
import uuid
import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import DatabaseSettings, get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url
from backend.main import create_app
from backend.models.intelligence import AiReport, ReportApproval, ReportPublication
from backend.publishing import (
    TELEGRAM_MAX_MESSAGE_LENGTH,
    TelegramAmbiguousTimeoutError,
    TelegramConfigurationError,
    TelegramPublishError,
    TelegramPublisher,
    format_report_for_telegram,
    publish_report_to_telegram,
)

FAKE_BOT_TOKEN = "999999:SUPER_SECRET_BOT_TOKEN_XYZ"
FAKE_CHAT_ID = "-1001234567890"
T0 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=timezone.utc)


def _settings_with_telegram(*, token: str | None = FAKE_BOT_TOKEN, chat_id: str | None = FAKE_CHAT_ID) -> DatabaseSettings:
    return DatabaseSettings(
        _env_file=None,
        telegram_bot_token=token,  # type: ignore[arg-type]
        telegram_channel_chat_id=chat_id,
    )


def _sample_report(*, status: str = "approved", long_summary: bool = False) -> AiReport:
    summary = ("SOL market snapshot <test> & analysis. " * 200) if long_summary else "SOL market snapshot <test> & calm trading."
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


@pytest.mark.asyncio
async def test_telegram_publisher_missing_config_rejected() -> None:
    no_token = TelegramPublisher(_settings_with_telegram(token=None, chat_id=FAKE_CHAT_ID))
    with pytest.raises(TelegramConfigurationError, match="TELEGRAM_BOT_TOKEN"):
        await no_token.send_message("hello")

    no_chat = TelegramPublisher(_settings_with_telegram(token=FAKE_BOT_TOKEN, chat_id=None))
    with pytest.raises(TelegramConfigurationError, match="TELEGRAM_CHANNEL_CHAT_ID"):
        await no_chat.send_message("hello")


@pytest.mark.asyncio
async def test_telegram_publisher_success_failure_timeout_and_token_secrecy(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    settings = _settings_with_telegram()

    # 1. Success response
    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.scheme == "https"
        assert request.url.path.endswith("/sendMessage")
        return httpx.Response(
            200,
            json={"ok": True, "result": {"message_id": 4242, "chat": {"id": -1001234567890}}},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        pub = TelegramPublisher(settings, http_client=client)
        result = await pub.send_message("Test brief")
        assert result.message_id == 4242
        assert result.chat_id == "-1001234567890"
        assert result.external_ref == "telegram:-1001234567890:4242"

    # 2. API failure response containing echoed token -> must be scrubbed
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"ok": False, "description": f"Bad Request for bot {FAKE_BOT_TOKEN}"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)) as client:
        pub = TelegramPublisher(settings, http_client=client)
        with pytest.raises(TelegramPublishError) as exc_info:
            await pub.send_message("Test brief")
        assert FAKE_BOT_TOKEN not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)

    # 3. Timeout -> raises TelegramAmbiguousTimeoutError without retrying
    call_count = 0

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        raise httpx.ReadTimeout(f"Timed out calling https://api.telegram.org/bot{FAKE_BOT_TOKEN}/sendMessage")

    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as client:
        pub = TelegramPublisher(settings, http_client=client)
        with pytest.raises(TelegramAmbiguousTimeoutError) as exc_info:
            await pub.send_message("Test brief")
        assert call_count == 1  # Never blindly retried
        assert FAKE_BOT_TOKEN not in str(exc_info.value)

    # Confirm secret token never appeared in any log record
    for record in caplog.records:
        assert FAKE_BOT_TOKEN not in record.getMessage()


@pytest.mark.asyncio
async def test_telegram_status_and_missing_config_api_responses_never_expose_secret() -> None:
    cfg = _settings_with_telegram(token=FAKE_BOT_TOKEN, chat_id=None)
    app = create_app(settings=cfg)

    class _NoopSessionFactory:
        def __call__(self):
            raise AssertionError("Should fail config check before touching DB")

    app.state.session_factory = _NoopSessionFactory()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        status_res = await client.get("/api/v1/reports/publishing/telegram/status")
        assert status_res.status_code == 200
        assert status_res.headers.get("cache-control") == "no-store"
        body = status_res.json()
        assert body == {
            "channel": "telegram",
            "configured": False,
            "bot_token_configured": True,
            "destination_configured": False,
        }
        assert FAKE_BOT_TOKEN not in status_res.text

        pub_res = await client.post(f"/api/v1/reports/{uuid.uuid4()}/publish/telegram")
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
async def test_pg_telegram_publishing_lifecycle_duplicate_protection_failure_and_timeout() -> None:
    """Verify full PostgreSQL persistence for Telegram publishing using mocked HTTP."""
    engine = await _require_live_engine()
    settings = _settings_with_telegram()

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
                rejected_rep = _sample_report(status="rejected")
                approved_ok = _sample_report(status="approved")
                approved_fail = _sample_report(status="approved")
                approved_timeout = _sample_report(status="approved")
                session.add_all([draft_rep, rejected_rep, approved_ok, approved_fail, approved_timeout])
                await session.commit()

            app = create_app(engine=engine, settings=settings)
            app.state.engine = engine
            app.state.session_factory = scoped_factory

            # 1. Reject draft and rejected reports (409 Conflict)
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"ok": True, "result": {"message_id": 1}}))
            ) as mock_tg_http:
                app.state.telegram_publisher = TelegramPublisher(settings, http_client=mock_tg_http)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    assert (await client.post(f"/api/v1/reports/{draft_rep.id}/publish/telegram")).status_code == 409
                    assert (await client.post(f"/api/v1/reports/{rejected_rep.id}/publish/telegram")).status_code == 409

                    # 2. Successful publication on approved report
                    ok_res = await client.post(f"/api/v1/reports/{approved_ok.id}/publish/telegram")
                    assert ok_res.status_code == 200
                    assert FAKE_BOT_TOKEN not in ok_res.text
                    ok_body = ok_res.json()
                    assert ok_body["report"]["status"] == "published"
                    assert ok_body["publication"]["channel"] == "telegram"
                    assert ok_body["publication"]["status"] == "published"
                    assert ok_body["publication"]["external_ref"] == f"telegram:{FAKE_CHAT_ID}:1"
                    assert len(ok_body["report"]["publications"]) == 1

                    # 3. Duplicate submission on already-published report -> 409 Conflict
                    dup_res = await client.post(f"/api/v1/reports/{approved_ok.id}/publish/telegram")
                    assert dup_res.status_code == 409

            # 4. Definite Telegram API failure -> persists 'failed', keeps report 'approved', returns 502
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(400, json={"ok": False, "description": f"chat not found {FAKE_BOT_TOKEN}"})
                )
            ) as fail_http:
                app.state.telegram_publisher = TelegramPublisher(settings, http_client=fail_http)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    fail_res = await client.post(f"/api/v1/reports/{approved_fail.id}/publish/telegram")
                    assert fail_res.status_code == 502
                    assert FAKE_BOT_TOKEN not in fail_res.text

                    detail_after_fail = (await client.get(f"/api/v1/reports/{approved_fail.id}")).json()
                    assert detail_after_fail["status"] == "approved"
                    assert len(detail_after_fail["publications"]) == 1
                    assert detail_after_fail["publications"][0]["status"] == "failed"
                    assert FAKE_BOT_TOKEN not in (detail_after_fail["publications"][0]["error_message"] or "")

            # 5. Network timeout -> persists 'pending' + blocks blind duplicate retry (504 then 409)
            def _raise_timeout(req: httpx.Request) -> httpx.Response:
                raise httpx.ReadTimeout("timeout")

            async with httpx.AsyncClient(transport=httpx.MockTransport(_raise_timeout)) as timeout_http:
                app.state.telegram_publisher = TelegramPublisher(settings, http_client=timeout_http)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    to_res = await client.post(f"/api/v1/reports/{approved_timeout.id}/publish/telegram")
                    assert to_res.status_code == 504

                    # Second attempt is blocked by the pending record (duplicate protection!)
                    retry_res = await client.post(f"/api/v1/reports/{approved_timeout.id}/publish/telegram")
                    assert retry_res.status_code == 409

            # Verify approval history untouched (0 approvals created by publishing)
            async with scoped_factory() as session:
                app_count = await session.scalar(
                    select(func.count())
                    .select_from(ReportApproval)
                    .where(ReportApproval.report_id == approved_ok.id)
                )
                pub_count = await session.scalar(
                    select(func.count())
                    .select_from(ReportPublication)
                    .where(ReportPublication.report_id == approved_ok.id)
                )
                assert app_count == 0
                assert pub_count == 1

            await trans.rollback()
    finally:
        await engine.dispose()
