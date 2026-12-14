"""Focused V2.7-C1 tests: PostgreSQL UNLOGGED distributed rate limiting,
auth IP/wallet throttling, public GET throttling, authenticated mutation throttling,
proxy trust / spoof resistance, concurrency, multi-worker sharing, failure policies,
and health endpoint accessibility.
"""

import asyncio
from datetime import datetime, timezone
import uuid

import httpx
from pydantic import SecretStr
import pytest
from sqlalchemy import text

from backend.api.rate_limit import (
    clear_fallback_memory_buckets,
    consume_rate_limit_bucket,
    derive_bucket_key,
    resolve_client_ip,
)
from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.main import create_app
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


class _BrokenSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def execute(self, *_args, **_kwargs):
        raise RuntimeError("simulated_pg_outage")

    async def commit(self):
        return None

    async def rollback(self):
        return None


class _BrokenSessionFactory:
    """Test double simulating a PostgreSQL query/connection outage in the rate-limit store."""

    def __call__(self):
        return _BrokenSession()


# ---------------------------------------------------------------------------
# Unit tests: Keyed HMAC hashing & proxy IP resolution
# ---------------------------------------------------------------------------


def test_bucket_key_uses_keyed_hmac_and_hides_raw_wallet() -> None:
    settings_a, _, wallet = build_test_admin_settings()
    settings_b, _, _ = build_test_admin_settings(
        smip_auth_session_secret=SecretStr("different-secret-minimum-32-chars-9876543210")
    )
    k1 = derive_bucket_key(
        scope="auth_challenge:wallet",
        identity=wallet,
        settings=settings_a,
        require_configured_secret=True,
    )
    k2 = derive_bucket_key(
        scope="auth_challenge:wallet",
        identity=wallet,
        settings=settings_b,
        require_configured_secret=True,
    )
    assert wallet not in k1
    assert k1.startswith("auth_challenge:wallet:")
    assert k1 != k2  # Keyed HMAC prevents offline enumeration across secrets


def test_resolve_client_ip_proxy_trust_and_malformed_header_safety() -> None:
    class _DummyClient:
        def __init__(self, host: str) -> None:
            self.host = host

    class _DummyReq:
        def __init__(self, host: str, headers: dict[str, str]) -> None:
            self.client = _DummyClient(host)
            self.headers = headers

    s_untrusted, _, _ = build_test_admin_settings(smip_auth_trust_proxy_headers=False)
    s_trusted, _, _ = build_test_admin_settings(smip_auth_trust_proxy_headers=True)

    req_spoof = _DummyReq("127.0.0.1", {"x-forwarded-for": "203.0.113.55, 10.0.0.1"})
    assert resolve_client_ip(req_spoof, s_untrusted) == "127.0.0.1"  # type: ignore[arg-type]
    assert resolve_client_ip(req_spoof, s_trusted) == "203.0.113.55"  # type: ignore[arg-type]

    # Malformed X-Forwarded-For falls back safely to direct client host
    req_malformed = _DummyReq("198.51.100.7", {"x-forwarded-for": "not-an-ip; DROP TABLE"})
    assert resolve_client_ip(req_malformed, s_trusted) == "198.51.100.7"  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Live PostgreSQL integration tests: UNLOGGED table, concurrency, multi-worker & endpoints
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_7_c1_unlogged_schema_concurrency_and_multi_worker_sharing() -> None:
    """Verify api_rate_limit_buckets is UNLOGGED, smip_app has least-privilege DML,
    concurrent requests cannot exceed limit, and two independent worker engines share counters."""
    app_engine_w1, mig_engine = await _require_live_engines()
    app_engine_w2 = create_engine_from_url(_get_live_app_url() or "")
    sf_w1 = create_session_factory(app_engine_w1)
    sf_w2 = create_session_factory(app_engine_w2)
    mig_sf = create_session_factory(mig_engine)

    # Use an ephemeral unique test secret so bucket keys are isolated and easy to clean up.
    test_secret = SecretStr(f"v27-c1-conc-test-secret-{uuid.uuid4().hex}")
    settings, _, _ = build_test_admin_settings(smip_auth_session_secret=test_secret)
    test_scope = f"test_conc_{uuid.uuid4().hex[:8]}"
    test_identity = f"203.0.113.{uuid.uuid4().int % 200 + 1}"
    expected_bkey = derive_bucket_key(
        scope=test_scope,
        identity=test_identity,
        settings=settings,
        require_configured_secret=True,
    )

    try:
        # 1. Verify table is UNLOGGED (relpersistence = 'u') and smip_app has DML grants.
        async with app_engine_w1.connect() as conn:
            relpers = (
                await conn.execute(
                    text("SELECT relpersistence::text FROM pg_class WHERE relname = 'api_rate_limit_buckets'")
                )
            ).scalar_one()
            assert relpers == "u"

            privs = (
                await conn.execute(
                    text(
                        "SELECT "
                        "has_table_privilege('smip_app', 'api_rate_limit_buckets', 'SELECT') AS s, "
                        "has_table_privilege('smip_app', 'api_rate_limit_buckets', 'INSERT') AS i, "
                        "has_table_privilege('smip_app', 'api_rate_limit_buckets', 'UPDATE') AS u, "
                        "has_table_privilege('smip_app', 'api_rate_limit_buckets', 'DELETE') AS d"
                    )
                )
            ).mappings().one()
            assert privs["s"] and privs["i"] and privs["u"] and privs["d"]

        # 2. Concurrency & multi-worker test: 12 concurrent calls split across 2 separate engines
        #    against a bucket limit of 5 -> EXACTLY 5 allowed, 7 rejected!
        now_fixed = datetime.now(timezone.utc)
        tasks = [
            consume_rate_limit_bucket(
                sf_w1 if idx % 2 == 0 else sf_w2,
                scope=test_scope,
                identity=test_identity,
                limit=5,
                settings=settings,
                require_configured_secret=True,
                failure_policy="fail_closed",
                now_utc=now_fixed,
            )
            for idx in range(12)
        ]
        decisions = await asyncio.gather(*tasks)
        allowed_count = sum(1 for d in decisions if d.allowed)
        denied_count = sum(1 for d in decisions if not d.allowed)
        assert allowed_count == 5
        assert denied_count == 7
        assert all(1 <= d.retry_after_seconds <= 60 for d in decisions if not d.allowed)

    finally:
        async with mig_sf() as msession:
            await msession.execute(
                text("DELETE FROM api_rate_limit_buckets WHERE bucket_key = :bk"),
                {"bk": expected_bkey},
            )
            await msession.commit()
        await app_engine_w1.dispose()
        await app_engine_w2.dispose()
        await mig_engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_7_c1_endpoint_throttling_proxy_trust_and_failure_policies() -> None:
    """Verify IP/wallet throttling on challenge & verify, public GET throttling,
    health exemption, proxy spoof resistance, authenticated mutation throttling,
    failure policies, and normal auth/CSRF functionality."""
    app_engine, mig_engine = await _require_live_engines()
    app_sf = create_session_factory(app_engine)
    mig_sf = create_session_factory(mig_engine)

    # Unique per-test HMAC secret isolates all rate-limit buckets cleanly.
    unique_secret = SecretStr(f"v27-c1-ep-test-secret-{uuid.uuid4().hex}")
    settings, admin_priv, admin_wallet = build_test_admin_settings(
        database_url=SecretStr(_get_live_app_url() or ""),
        smip_auth_session_secret=unique_secret,
        smip_auth_trust_proxy_headers=False,
        smip_rate_limit_auth_challenge_ip_per_min=5,
        smip_rate_limit_auth_challenge_wallet_per_min=2,
        smip_rate_limit_auth_verify_ip_per_min=5,
        smip_rate_limit_auth_verify_wallet_per_min=2,
        smip_rate_limit_workspace_mutation_per_min=2,
        smip_rate_limit_admin_mutation_per_min=2,
        smip_rate_limit_public_get_per_min=3,
    )
    _, wallet_1 = generate_test_solana_keypair()
    _, wallet_2 = generate_test_solana_keypair()
    _, wallet_3 = generate_test_solana_keypair()
    _, wallet_4 = generate_test_solana_keypair()

    created_wallets = [admin_wallet, wallet_1, wallet_2, wallet_3, wallet_4]
    cleanup_keys: list[str] = []

    def _track(scope: str, identity: str, cfg=settings) -> None:
        cleanup_keys.append(
            derive_bucket_key(
                scope=scope, identity=identity, settings=cfg, require_configured_secret=True
            )
        )

    try:
        app = create_app(engine=app_engine, settings=settings)
        app.state.engine = app_engine
        app.state.session_factory = app_sf
        app.state.settings = settings
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as client:
            # 1. Challenge wallet limit (2/min) + Retry-After + generic body (no bucket key leak)
            _track("auth_challenge:ip", "127.0.0.1")
            _track("auth_challenge:wallet", wallet_1)
            r1 = await client.post(
                "/api/v1/auth/challenge",
                json={"wallet_address": wallet_1},
                headers={"Origin": TEST_ORIGIN},
            )
            r2 = await client.post(
                "/api/v1/auth/challenge",
                json={"wallet_address": wallet_1},
                headers={"Origin": TEST_ORIGIN},
            )
            r3 = await client.post(
                "/api/v1/auth/challenge",
                json={"wallet_address": wallet_1},
                headers={"Origin": TEST_ORIGIN},
            )
            assert r1.status_code == 200
            assert r2.status_code == 200
            assert r3.status_code == 429
            assert "retry-after" in r3.headers
            assert 1 <= int(r3.headers["retry-after"]) <= 60
            assert wallet_1 not in r3.text
            assert "auth_challenge" not in r3.text

            # 2. Proxy-header spoof resistance when smip_auth_trust_proxy_headers=False:
            #    Sending different X-Forwarded-For values STILL hits the same 127.0.0.1 IP bucket (limit 5).
            for idx, w in enumerate((wallet_2, wallet_3)):
                _track("auth_challenge:wallet", w)
                r = await client.post(
                    "/api/v1/auth/challenge",
                    json={"wallet_address": w},
                    headers={"Origin": TEST_ORIGIN, "X-Forwarded-For": f"198.51.100.{idx + 1}"},
                )
                assert r.status_code == 200

            # 6th challenge from 127.0.0.1 (despite spoofed X-Forwarded-For) -> 429 IP limit!
            _track("auth_challenge:wallet", wallet_4)
            r_ip_blocked = await client.post(
                "/api/v1/auth/challenge",
                json={"wallet_address": wallet_4},
                headers={"Origin": TEST_ORIGIN, "X-Forwarded-For": "198.51.100.99"},
            )
            assert r_ip_blocked.status_code == 429
            assert "retry-after" in r_ip_blocked.headers

            # 3. Verify wallet throttling (2/min) & IP throttling (5/min) — failed signatures count!
            _track("auth_verify:ip", "127.0.0.1")
            _track("auth_verify:wallet", wallet_1)
            fake_sig = "1" * 88
            cid = r1.json()["challenge_id"]
            v1 = await client.post(
                "/api/v1/auth/verify",
                json={"challenge_id": cid, "wallet_address": wallet_1, "signature": fake_sig},
                headers={"Origin": TEST_ORIGIN},
            )
            v2 = await client.post(
                "/api/v1/auth/verify",
                json={"challenge_id": cid, "wallet_address": wallet_1, "signature": fake_sig},
                headers={"Origin": TEST_ORIGIN},
            )
            v3 = await client.post(
                "/api/v1/auth/verify",
                json={"challenge_id": cid, "wallet_address": wallet_1, "signature": fake_sig},
                headers={"Origin": TEST_ORIGIN},
            )
            assert v1.status_code == 401
            assert v2.status_code == 401
            assert v3.status_code == 429

            # 4. Public GET throttling (3/min) + /health remains accessible!
            _track("public_get:ip", "127.0.0.1")
            for _ in range(3):
                rg = await client.get("/api/v1/reports")
                assert rg.status_code == 200
            rg_429 = await client.get("/api/v1/reports")
            assert rg_429.status_code == 429
            assert "retry-after" in rg_429.headers

            # Health check MUST NOT be blocked by public GET rate limit
            health_resp = await client.get("/health")
            assert health_resp.status_code == 200

        # 5. Trusted proxy headers enabled -> distinct X-Forwarded-For IPs get separate buckets
        trusted_settings, t_admin_priv, t_admin_wallet = build_test_admin_settings(
            database_url=SecretStr(_get_live_app_url() or ""),
            smip_auth_session_secret=SecretStr(f"v27-c1-trusted-{uuid.uuid4().hex}"),
            smip_auth_trust_proxy_headers=True,
            smip_rate_limit_auth_challenge_ip_per_min=10,
            smip_rate_limit_auth_challenge_wallet_per_min=5,
            smip_rate_limit_auth_verify_ip_per_min=10,
            smip_rate_limit_auth_verify_wallet_per_min=5,
            smip_rate_limit_admin_mutation_per_min=2,
            smip_rate_limit_public_get_per_min=1,
        )
        created_wallets.append(t_admin_wallet)
        _track("public_get:ip", "203.0.113.10", trusted_settings)
        _track("public_get:ip", "203.0.113.11", trusted_settings)
        _track("auth_challenge:ip", "127.0.0.1", trusted_settings)
        _track("auth_challenge:wallet", t_admin_wallet, trusted_settings)
        _track("auth_verify:ip", "127.0.0.1", trusted_settings)
        _track("auth_verify:wallet", t_admin_wallet, trusted_settings)

        app_trusted = create_app(engine=app_engine, settings=trusted_settings)
        app_trusted.state.engine = app_engine
        app_trusted.state.session_factory = app_sf
        app_trusted.state.settings = trusted_settings

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_trusted), base_url=TEST_ORIGIN
        ) as tclient:
            # IP A hits limit of 1, IP B still succeeds!
            assert (
                await tclient.get("/api/v1/reports", headers={"X-Forwarded-For": "203.0.113.10"})
            ).status_code == 200
            assert (
                await tclient.get("/api/v1/reports", headers={"X-Forwarded-For": "203.0.113.10"})
            ).status_code == 429
            assert (
                await tclient.get("/api/v1/reports", headers={"X-Forwarded-For": "203.0.113.11"})
            ).status_code == 200

            # 6. Normal admin auth + CSRF + authenticated mutation throttling by user_id (2/min)
            admin_csrf = await authenticate_admin_client(
                tclient, priv_key=t_admin_priv, wallet_address=t_admin_wallet
            )
            sess_info = (await tclient.get("/api/v1/auth/session")).json()
            assert sess_info["authenticated"] is True
            t_admin_uid = sess_info["user_id"]
            _track("admin_mut:user", t_admin_uid, trusted_settings)
            headers = {"Origin": TEST_ORIGIN, "X-CSRF-Token": admin_csrf}

            # 2 allowed mutations, 3rd returns 429 (proving zero duplicate counting on require_admin_session!)
            _, sub1_w = generate_test_solana_keypair()
            _, sub2_w = generate_test_solana_keypair()
            _, sub3_w = generate_test_solana_keypair()
            created_wallets.extend([sub1_w, sub2_w, sub3_w])

            m1 = await tclient.post(
                "/api/v1/admin/users", json={"wallet_address": sub1_w}, headers=headers
            )
            m2 = await tclient.post(
                "/api/v1/admin/users", json={"wallet_address": sub2_w}, headers=headers
            )
            m3 = await tclient.post(
                "/api/v1/admin/users", json={"wallet_address": sub3_w}, headers=headers
            )
            assert m1.status_code == 201
            assert m2.status_code == 201
            assert m3.status_code == 429
            assert "retry-after" in m3.headers

        # 7. Store failure policies:
        #    - Auth challenge fails CLOSED (503) when DB store is unavailable
        #    - Public GET with fallback_memory still enforces 429 when DB store is unavailable
        #    - Public GET with fail_closed returns 503 when DB store is unavailable
        clear_fallback_memory_buckets()
        broken_settings_fallback, _, _ = build_test_admin_settings(
            smip_auth_session_secret=SecretStr(f"v27-c1-broken-fb-{uuid.uuid4().hex}"),
            smip_rate_limit_public_get_per_min=1,
            smip_rate_limit_public_get_failure_mode="fallback_memory",
        )
        app_broken_fb = create_app(engine=app_engine, settings=broken_settings_fallback)
        app_broken_fb.state.session_factory = _BrokenSessionFactory()
        app_broken_fb.state.settings = broken_settings_fallback

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_broken_fb, raise_app_exceptions=False),
            base_url=TEST_ORIGIN,
        ) as bclient:
            # Auth fails closed -> 503
            auth_503 = await bclient.post(
                "/api/v1/auth/challenge",
                json={"wallet_address": wallet_1},
                headers={"Origin": TEST_ORIGIN},
            )
            assert auth_503.status_code == 503

            # Public GET emergency memory fallback: 2nd request is still throttled with 429!
            _ = await bclient.get("/api/v1/reports")
            pub_fb_429 = await bclient.get("/api/v1/reports")
            assert pub_fb_429.status_code == 429

        broken_settings_closed, _, _ = build_test_admin_settings(
            smip_auth_session_secret=SecretStr(f"v27-c1-broken-fc-{uuid.uuid4().hex}"),
            smip_rate_limit_public_get_per_min=1,
            smip_rate_limit_public_get_failure_mode="fail_closed",
        )
        app_broken_fc = create_app(engine=app_engine, settings=broken_settings_closed)
        app_broken_fc.state.session_factory = _BrokenSessionFactory()
        app_broken_fc.state.settings = broken_settings_closed

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_broken_fc), base_url=TEST_ORIGIN
        ) as fcclient:
            pub_503 = await fcclient.get("/api/v1/reports")
            assert pub_503.status_code == 503

    finally:
        clear_fallback_memory_buckets()
        async with mig_sf() as msession:
            if cleanup_keys:
                await msession.execute(
                    text("DELETE FROM api_rate_limit_buckets WHERE bucket_key = ANY(:bkeys)"),
                    {"bkeys": list(set(cleanup_keys))},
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
