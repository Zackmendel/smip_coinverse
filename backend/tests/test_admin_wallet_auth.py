"""Focused unit and PostgreSQL integration tests for V2.4 Solana wallet admin auth & access boundaries."""

from datetime import datetime, timedelta, timezone
import uuid
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.auth.solana import (
    build_siws_challenge_message,
    decode_base58,
    encode_base58,
    validate_solana_public_key,
    verify_solana_signature,
)
from backend.config import DatabaseSettings, get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url
from backend.main import create_app
from backend.models.auth import AdminAuthChallenge, AdminAuthSession
from backend.models.intelligence import AiReport


def _generate_solana_keypair() -> tuple[Ed25519PrivateKey, str]:
    priv = Ed25519PrivateKey.generate()
    pub_bytes = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return priv, encode_base58(pub_bytes)


def _sign_b58(priv: Ed25519PrivateKey, message: str) -> str:
    return encode_base58(priv.sign(message.encode("utf-8")))


# ---------------------------------------------------------------------------
# Offline Unit Tests (Ed25519, Base58, SIWS, fail-closed config)
# ---------------------------------------------------------------------------


def test_solana_base58_and_ed25519_verification() -> None:
    priv, pub_b58 = _generate_solana_keypair()
    other_priv, other_pub_b58 = _generate_solana_keypair()

    assert len(validate_solana_public_key(pub_b58)) == 32
    assert decode_base58(pub_b58) == priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    now = datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc)
    msg = build_siws_challenge_message(
        domain="127.0.0.1:3000",
        origin="http://127.0.0.1:3000",
        wallet_address=pub_b58,
        nonce="test-nonce-123456",
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
    )
    sig = _sign_b58(priv, msg)

    assert verify_solana_signature(wallet_address=pub_b58, message=msg, signature_b58=sig) is True
    assert verify_solana_signature(wallet_address=pub_b58, message=msg + "x", signature_b58=sig) is False
    assert verify_solana_signature(wallet_address=other_pub_b58, message=msg, signature_b58=sig) is False
    assert verify_solana_signature(wallet_address=pub_b58, message=msg, signature_b58="1" * 64) is False
    assert verify_solana_signature(wallet_address="not-valid-b58!!!", message=msg, signature_b58=sig) is False

    # Other wallet signs validly for its own key, not admin key
    other_sig = _sign_b58(other_priv, msg)
    assert verify_solana_signature(wallet_address=pub_b58, message=msg, signature_b58=other_sig) is False


def test_missing_or_short_session_secret_fails_closed() -> None:
    _, pub_b58 = _generate_solana_keypair()
    cfg_missing = DatabaseSettings(
        _env_file=None,
        smip_admin_wallet_address=pub_b58,
        smip_auth_session_secret=None,
    )
    assert cfg_missing.admin_auth_configured is False
    with pytest.raises(ValueError, match="SMIP_AUTH_SESSION_SECRET"):
        cfg_missing.require_admin_auth_config()

    cfg_short = DatabaseSettings(
        _env_file=None,
        smip_admin_wallet_address=pub_b58,
        smip_auth_session_secret=SecretStr("too-short"),
    )
    assert cfg_short.admin_auth_configured is False
    with pytest.raises(ValueError, match="at least 32 characters"):
        cfg_short.require_admin_auth_config()


# ---------------------------------------------------------------------------
# PostgreSQL Integration Tests (Auth Lifecycle + Public/Admin Boundaries)
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_admin_wallet_auth_lifecycle_and_report_boundaries_pg() -> None:
    """End-to-end PostgreSQL verification of Solana wallet auth and public/admin report boundaries."""
    base_settings = get_database_settings()
    engine = create_engine_from_url(base_settings.require_database_url())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip(f"PostgreSQL unavailable: {health.detail}")

    admin_priv, admin_wallet = _generate_solana_keypair()
    other_priv, other_wallet = _generate_solana_keypair()
    test_secret = "smip-test-auth-secret-minimum-32-bytes-0123456789abcdef"

    auth_settings = DatabaseSettings(
        _env_file=None,
        database_url=base_settings.database_url,
        cors_origins=["http://127.0.0.1:3000", "http://localhost:3000"],
        smip_admin_wallet_address=admin_wallet,
        smip_auth_session_secret=SecretStr(test_secret),
        smip_auth_session_ttl_hours=12,
        smip_auth_challenge_ttl_minutes=5,
    )

    now = datetime.now(timezone.utc).replace(microsecond=0)
    suffix = uuid.uuid4().hex[:8]

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            session_factory = async_sessionmaker(
                bind=conn,
                class_=AsyncSession,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )

            # Seed 4 reports representing every access boundary:
            # 1. Public validated published report -> visible to public AND admin
            # 2. Internal V1 draft -> admin ONLY
            # 3. Withheld failed public report -> admin ONLY
            # 4. Private draft -> admin ONLY
            async with session_factory() as session:
                pub_report = AiReport(
                    scope_type="ecosystem",
                    report_type="daily_brief",
                    visibility="public",
                    publication_status="published",
                    validation_status="passed",
                    slug=f"daily-brief-auth-{suffix}",
                    published_at=now,
                    title="Public Published Daily Brief",
                    report_json={"executive_summary": "Public summary."},
                    model_name="gemini-3.8-flash-mock",
                )
                internal_draft = AiReport(
                    scope_type="market",
                    report_type="legacy_v1",
                    visibility="internal",
                    publication_status="unpublished",
                    validation_status="legacy_unverified",
                    status="draft",
                    title="Internal Draft Report",
                    report_json={"executive_summary": "Internal draft."},
                    model_name="gemini-3.8-flash-mock",
                )
                withheld_report = AiReport(
                    scope_type="ecosystem",
                    report_type="liquidity_watch",
                    visibility="public",
                    publication_status="withheld",
                    validation_status="failed",
                    validation_errors_json=["NumericClaim mismatch"],
                    title="Withheld Failed Report",
                    report_json={"executive_summary": "Withheld."},
                    model_name="gemini-3.8-flash-mock",
                )
                from backend.repositories.users import reconcile_bootstrap_admin

                owner_user = await reconcile_bootstrap_admin(
                    session, admin_wallet_address=admin_wallet
                )
                private_report = AiReport(
                    scope_type="asset",
                    report_type="token_research",
                    visibility="private",
                    owner_user_id=owner_user.id,
                    publication_status="unpublished",
                    validation_status="passed",
                    title="Private Research Draft",
                    report_json={"executive_summary": "Private."},
                    model_name="gemini-3.8-flash-mock",
                )
                session.add_all([pub_report, internal_draft, withheld_report, private_report])
                await session.commit()

            app = create_app(settings=auth_settings)
            app.state.engine = engine
            app.state.session_factory = session_factory
            transport = httpx.ASGITransport(app=app)
            origin_headers = {"Origin": "http://127.0.0.1:3000"}

            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://127.0.0.1",
            ) as client:
                # 1. Public visitor session check
                s0 = await client.get("/api/v1/auth/session")
                assert s0.status_code == 200
                assert s0.json()["authenticated"] is False
                assert s0.json()["role"] == "public"

                # 2. Public visitor can read public report (by slug & UUID)
                assert (await client.get(f"/api/v1/reports/{pub_report.slug}")).status_code == 200
                assert (await client.get(f"/api/v1/reports/{pub_report.id}")).status_code == 200

                # 3. Public visitor DENIED internal, draft, withheld, and private reports
                #    (even when passing bypass query params public_only=false&visibility=internal&status=draft)
                pub_list = await client.get(
                    "/api/v1/reports",
                    params={
                        "public_only": "false",
                        "visibility": "internal",
                        "status": "draft",
                        "limit": 200,
                    },
                )
                assert pub_list.status_code == 200
                returned_ids = {item["id"] for item in pub_list.json()["items"]}
                assert str(pub_report.id) in returned_ids
                assert str(internal_draft.id) not in returned_ids
                assert str(withheld_report.id) not in returned_ids
                assert str(private_report.id) not in returned_ids

                for forbidden_id in (internal_draft.id, withheld_report.id, private_report.id):
                    assert (await client.get(f"/api/v1/reports/{forbidden_id}")).status_code == 404

                # 4. Public visitor DENIED administrative endpoints (401)
                assert (await client.get("/api/v1/reports/publishing/telegram/status")).status_code == 401
                assert (
                    await client.post(f"/api/v1/reports/{internal_draft.id}/submit-for-review")
                ).status_code == 401
                assert (
                    await client.post(
                        f"/api/v1/reports/{internal_draft.id}/approve",
                        json={"reviewer": "attacker"},
                    )
                ).status_code == 401
                assert (
                    await client.post(
                        f"/api/v1/reports/{internal_draft.id}/publish/telegram",
                        json={"destination": "channel"},
                    )
                ).status_code == 401

                # 5. Malformed wallet address rejected
                bad_addr = await client.post(
                    "/api/v1/auth/challenge",
                    json={"wallet_address": "00000000000000000000000000000000"},
                    headers=origin_headers,
                )
                assert bad_addr.status_code == 422

                # 6. Invalid signature rejected AND consumes challenge (prevents replay)
                ch1 = (
                    await client.post(
                        "/api/v1/auth/challenge",
                        json={"wallet_address": admin_wallet},
                        headers=origin_headers,
                    )
                ).json()
                bad_sig_resp = await client.post(
                    "/api/v1/auth/verify",
                    json={
                        "challenge_id": ch1["challenge_id"],
                        "wallet_address": admin_wallet,
                        "signature": _sign_b58(admin_priv, "wrong message"),
                    },
                    headers=origin_headers,
                )
                assert bad_sig_resp.status_code == 401
                # Replay with valid signature against already-consumed ch1 MUST fail
                replay_after_fail = await client.post(
                    "/api/v1/auth/verify",
                    json={
                        "challenge_id": ch1["challenge_id"],
                        "wallet_address": admin_wallet,
                        "signature": _sign_b58(admin_priv, ch1["message"]),
                    },
                    headers=origin_headers,
                )
                assert replay_after_fail.status_code == 401

                # 7. Unauthorised wallet with VALID Ed25519 signature rejected (403)
                ch_other = (
                    await client.post(
                        "/api/v1/auth/challenge",
                        json={"wallet_address": other_wallet},
                        headers=origin_headers,
                    )
                ).json()
                unauth_resp = await client.post(
                    "/api/v1/auth/verify",
                    json={
                        "challenge_id": ch_other["challenge_id"],
                        "wallet_address": other_wallet,
                        "signature": _sign_b58(other_priv, ch_other["message"]),
                    },
                    headers=origin_headers,
                )
                assert unauth_resp.status_code == 403

                # 8. Expired challenge rejected (401)
                ch_exp = (
                    await client.post(
                        "/api/v1/auth/challenge",
                        json={"wallet_address": admin_wallet},
                        headers=origin_headers,
                    )
                ).json()
                async with session_factory() as session:
                    await session.execute(
                        update(AdminAuthChallenge)
                        .where(AdminAuthChallenge.id == uuid.UUID(ch_exp["challenge_id"]))
                        .values(
                            issued_at=now - timedelta(minutes=20),
                            expires_at=now - timedelta(minutes=10),
                        )
                    )
                    await session.commit()
                exp_resp = await client.post(
                    "/api/v1/auth/verify",
                    json={
                        "challenge_id": ch_exp["challenge_id"],
                        "wallet_address": admin_wallet,
                        "signature": _sign_b58(admin_priv, ch_exp["message"]),
                    },
                    headers=origin_headers,
                )
                assert exp_resp.status_code == 401

                # 9. Valid admin wallet signature succeeds and sets HttpOnly session cookie
                ch_ok = (
                    await client.post(
                        "/api/v1/auth/challenge",
                        json={"wallet_address": admin_wallet},
                        headers=origin_headers,
                    )
                ).json()
                ok_sig = _sign_b58(admin_priv, ch_ok["message"])
                verify_ok = await client.post(
                    "/api/v1/auth/verify",
                    json={
                        "challenge_id": ch_ok["challenge_id"],
                        "wallet_address": admin_wallet,
                        "signature": ok_sig,
                    },
                    headers=origin_headers,
                )
                assert verify_ok.status_code == 200
                verify_body = verify_ok.json()
                assert verify_body["authenticated"] is True
                assert verify_body["role"] == "admin"
                assert verify_body["wallet_address"] == admin_wallet
                csrf_token = verify_body["csrf_token"]
                assert csrf_token

                # Replaying the exact same succeeded challenge MUST fail (401)
                replay_ok = await client.post(
                    "/api/v1/auth/verify",
                    json={
                        "challenge_id": ch_ok["challenge_id"],
                        "wallet_address": admin_wallet,
                        "signature": ok_sig,
                    },
                    headers=origin_headers,
                )
                assert replay_ok.status_code == 401

                # 10. Authenticated admin accesses session, internal reports, and Review Desk actions
                s1 = await client.get("/api/v1/auth/session")
                assert s1.status_code == 200
                assert s1.json()["authenticated"] is True

                admin_list = await client.get(
                    "/api/v1/reports",
                    params={"public_only": "false", "limit": 200},
                )
                assert admin_list.status_code == 200
                admin_ids = {item["id"] for item in admin_list.json()["items"]}
                assert str(internal_draft.id) in admin_ids
                assert str(withheld_report.id) in admin_ids
                assert str(private_report.id) in admin_ids

                assert (await client.get(f"/api/v1/reports/{internal_draft.id}")).status_code == 200
                assert (await client.get("/api/v1/reports/publishing/telegram/status")).status_code == 200

                # State-changing admin request WITHOUT CSRF token MUST be rejected (403)
                no_csrf = await client.post(
                    f"/api/v1/reports/{internal_draft.id}/submit-for-review",
                    headers=origin_headers,
                )
                assert no_csrf.status_code == 403

                # State-changing admin request WITH valid CSRF token succeeds!
                with_csrf = await client.post(
                    f"/api/v1/reports/{internal_draft.id}/submit-for-review",
                    headers={**origin_headers, "X-CSRF-Token": csrf_token},
                )
                assert with_csrf.status_code == 200
                assert with_csrf.json()["report"]["status"] == "in_review"

                # 11. Logout revokes session and clears cookie
                logout_resp = await client.post(
                    "/api/v1/auth/logout",
                    headers={**origin_headers, "X-CSRF-Token": csrf_token},
                )
                assert logout_resp.status_code == 200
                assert logout_resp.json()["authenticated"] is False

                assert (await client.get("/api/v1/auth/session")).json()["authenticated"] is False
                assert (await client.get(f"/api/v1/reports/{internal_draft.id}")).status_code == 404

                # 12. Expired session fails closed to public
                ch_sess_exp = (
                    await client.post(
                        "/api/v1/auth/challenge",
                        json={"wallet_address": admin_wallet},
                        headers=origin_headers,
                    )
                ).json()
                v_exp = await client.post(
                    "/api/v1/auth/verify",
                    json={
                        "challenge_id": ch_sess_exp["challenge_id"],
                        "wallet_address": admin_wallet,
                        "signature": _sign_b58(admin_priv, ch_sess_exp["message"]),
                    },
                    headers=origin_headers,
                )
                assert v_exp.status_code == 200
                async with session_factory() as session:
                    await session.execute(
                        update(AdminAuthSession)
                        .where(AdminAuthSession.wallet_address == admin_wallet)
                        .values(
                            issued_at=now - timedelta(hours=24),
                            expires_at=now - timedelta(hours=1),
                        )
                    )
                    await session.commit()
                assert (await client.get("/api/v1/auth/session")).json()["authenticated"] is False
                assert (await client.get(f"/api/v1/reports/{internal_draft.id}")).status_code == 404

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_session_restoration_csrf_after_refresh_cookie_attributes_and_proxy_trust_pg() -> None:
    """Verify full browser refresh session+CSRF restoration, cookie flags, and proxy-header safety."""
    base_settings = get_database_settings()
    engine = create_engine_from_url(base_settings.require_database_url())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip(f"PostgreSQL unavailable: {health.detail}")

    admin_priv, admin_wallet = _generate_solana_keypair()
    test_secret = "smip-test-restore-secret-minimum-32-bytes-0123456789abcdef"

    # Default: smip_auth_trust_proxy_headers=False -> spoofed X-Forwarded-Proto MUST be ignored
    settings_no_proxy = DatabaseSettings(
        _env_file=None,
        database_url=base_settings.database_url,
        cors_origins=["http://127.0.0.1:3000", "https://smip.example.com"],
        smip_admin_wallet_address=admin_wallet,
        smip_auth_session_secret=SecretStr(test_secret),
        smip_auth_trust_proxy_headers=False,
    )
    settings_trust_proxy = DatabaseSettings(
        _env_file=None,
        database_url=base_settings.database_url,
        cors_origins=["http://127.0.0.1:3000", "https://smip.example.com"],
        smip_admin_wallet_address=admin_wallet,
        smip_auth_session_secret=SecretStr(test_secret),
        smip_auth_trust_proxy_headers=True,
    )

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
                draft = AiReport(
                    scope_type="market",
                    report_type="legacy_v1",
                    visibility="internal",
                    publication_status="unpublished",
                    validation_status="legacy_unverified",
                    status="draft",
                    title="Refresh Restoration Test Draft",
                    report_json={"executive_summary": "Draft for restoration check."},
                    model_name="gemini-3.8-flash-mock",
                )
                session.add(draft)
                await session.commit()
                draft_id = draft.id

            # 1. Authenticate over HTTP with spoofed X-Forwarded-Proto: https while proxy trust is OFF
            app_http = create_app(settings=settings_no_proxy)
            app_http.state.engine = engine
            app_http.state.session_factory = session_factory
            origin_headers = {"Origin": "http://127.0.0.1:3000"}

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_http),
                base_url="http://127.0.0.1",
            ) as login_client:
                ch = (
                    await login_client.post(
                        "/api/v1/auth/challenge",
                        json={"wallet_address": admin_wallet},
                        headers={**origin_headers, "X-Forwarded-Proto": "https"},
                    )
                ).json()
                v_resp = await login_client.post(
                    "/api/v1/auth/verify",
                    json={
                        "challenge_id": ch["challenge_id"],
                        "wallet_address": admin_wallet,
                        "signature": _sign_b58(admin_priv, ch["message"]),
                    },
                    headers={**origin_headers, "X-Forwarded-Proto": "https"},
                )
                assert v_resp.status_code == 200
                set_cookie = v_resp.headers.get("set-cookie", "")
                # Spoofed X-Forwarded-Proto ignored: uses HTTP cookie name, HttpOnly, SameSite=lax, Path=/, no Domain
                assert "smip_admin_session=" in set_cookie
                assert "__Host-smip_admin_session=" not in set_cookie
                assert "httponly" in set_cookie.lower()
                assert "samesite=lax" in set_cookie.lower()
                assert "path=/" in set_cookie.lower()
                assert "domain=" not in set_cookie.lower()
                raw_cookie_value = login_client.cookies.get("smip_admin_session")
                assert raw_cookie_value

            # 2. Simulate full browser refresh: BRAND NEW client carrying ONLY the HttpOnly cookie (no CSRF in memory!)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_http),
                base_url="http://127.0.0.1",
                cookies={"smip_admin_session": raw_cookie_value},
            ) as refreshed_client:
                sess_resp = await refreshed_client.get("/api/v1/auth/session")
                assert sess_resp.status_code == 200
                sess_data = sess_resp.json()
                assert sess_data["authenticated"] is True
                assert sess_data["role"] == "admin"
                assert sess_data["wallet_address"] == admin_wallet
                restored_csrf = sess_data["csrf_token"]
                assert restored_csrf

                # Missing CSRF rejected (403)
                assert (
                    await refreshed_client.post(
                        f"/api/v1/reports/{draft_id}/submit-for-review",
                        headers=origin_headers,
                    )
                ).status_code == 403

                # Wrong CSRF rejected (403)
                assert (
                    await refreshed_client.post(
                        f"/api/v1/reports/{draft_id}/submit-for-review",
                        headers={**origin_headers, "X-CSRF-Token": "wrong-csrf-token"},
                    )
                ).status_code == 403

                # Untrusted Origin rejected (403)
                assert (
                    await refreshed_client.post(
                        f"/api/v1/reports/{draft_id}/submit-for-review",
                        headers={"Origin": "https://evil.example", "X-CSRF-Token": restored_csrf},
                    )
                ).status_code == 403

                # Untrusted Referer rejected when Origin is omitted (403)
                assert (
                    await refreshed_client.post(
                        f"/api/v1/reports/{draft_id}/submit-for-review",
                        headers={
                            "Referer": "https://evil.example/attack",
                            "X-CSRF-Token": restored_csrf,
                        },
                    )
                ).status_code == 403

                # Valid restored CSRF + trusted Origin succeeds without re-signing wallet!
                ok_post = await refreshed_client.post(
                    f"/api/v1/reports/{draft_id}/submit-for-review",
                    headers={**origin_headers, "X-CSRF-Token": restored_csrf},
                )
                assert ok_post.status_code == 200
                assert ok_post.json()["report"]["status"] == "in_review"

                # Logout revokes session server-side
                out = await refreshed_client.post(
                    "/api/v1/auth/logout",
                    headers={**origin_headers, "X-CSRF-Token": restored_csrf},
                )
                assert out.status_code == 200

            # 3. Replaying the revoked cookie in another browser context MUST fail closed
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_http),
                base_url="http://127.0.0.1",
                cookies={"smip_admin_session": raw_cookie_value},
            ) as revoked_client:
                assert (await revoked_client.get("/api/v1/auth/session")).json()["authenticated"] is False
                assert (
                    await revoked_client.get("/api/v1/reports/publishing/telegram/status")
                ).status_code == 401

            # 4. HTTPS cookie hardening (__Host- prefix, Secure, HttpOnly, SameSite=lax, Path=/, no Domain)
            app_https = create_app(settings=settings_trust_proxy)
            app_https.state.engine = engine
            app_https.state.session_factory = session_factory
            https_headers = {
                "Origin": "https://smip.example.com",
                "X-Forwarded-Proto": "https",
            }
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app_https),
                base_url="https://smip.example.com",
            ) as https_client:
                ch_h = (
                    await https_client.post(
                        "/api/v1/auth/challenge",
                        json={"wallet_address": admin_wallet},
                        headers=https_headers,
                    )
                ).json()
                v_h = await https_client.post(
                    "/api/v1/auth/verify",
                    json={
                        "challenge_id": ch_h["challenge_id"],
                        "wallet_address": admin_wallet,
                        "signature": _sign_b58(admin_priv, ch_h["message"]),
                    },
                    headers=https_headers,
                )
                assert v_h.status_code == 200
                sc = v_h.headers.get("set-cookie", "")
                assert "__Host-smip_admin_session=" in sc
                assert "secure" in sc.lower()
                assert "httponly" in sc.lower()
                assert "samesite=lax" in sc.lower()
                assert "path=/" in sc.lower()
                assert "domain=" not in sc.lower()

            await trans.rollback()
    finally:
        await engine.dispose()
