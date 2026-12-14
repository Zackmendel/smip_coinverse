"""Focused V2.6-C1 tests: schema constraints, composite tenant FKs, append-only triggers,
bootstrap admin reconciliation, multi-user wallet auth, live role authority, and admin user management.
"""

from datetime import datetime, timedelta, timezone
import uuid

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.main import create_app
from backend.models.auth import AdminAuthSession
from backend.models.intelligence import AiReport, IntelligenceEvent
from backend.models.workspace import (
    User,
    UserAlertAcknowledgement,
    UserAlertDelivery,
    UserAlertRule,
)
from backend.repositories import users as users_repo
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


async def _require_live_engine():
    url = _get_live_app_url()
    if not url:
        pytest.skip("DATABASE_URL not configured")
    engine = create_engine_from_url(url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        await engine.dispose()
        pytest.skip(f"PostgreSQL not reachable: {exc}")
    return engine


# ---------------------------------------------------------------------------
# Unit tests: OpenAPI routes & schema metadata
# ---------------------------------------------------------------------------


def test_v2_6_admin_users_openapi_routes_registered() -> None:
    app = create_app()
    paths = app.openapi()["paths"]
    assert set(paths["/api/v1/admin/users"].keys()) == {"get", "post"}
    assert set(paths["/api/v1/admin/users/{user_id}"].keys()) == {"patch"}
    assert set(paths["/api/v1/admin/users/{user_id}/deactivate"].keys()) == {"post"}
    assert set(paths["/api/v1/admin/users/{user_id}/reactivate"].keys()) == {"post"}


# ---------------------------------------------------------------------------
# Live PostgreSQL integration tests: grants, composite FKs, append-only & auth
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_6_schema_privileges_composite_fks_and_append_only_guards() -> None:
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    now = datetime.now(timezone.utc)

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            current_user = (await conn.execute(text("SELECT current_user"))).scalar_one()
            assert current_user == "smip_app"

            # 1. Verify least-privilege smip_app grants on new V2.6 tables.
            for tbl in ("users", "user_research_requests"):
                privs = (
                    await conn.execute(
                        text(
                            "SELECT "
                            "has_table_privilege('smip_app', :t, 'SELECT') AS s, "
                            "has_table_privilege('smip_app', :t, 'INSERT') AS i, "
                            "has_table_privilege('smip_app', :t, 'UPDATE') AS u, "
                            "has_table_privilege('smip_app', :t, 'DELETE') AS d"
                        ),
                        {"t": tbl},
                    )
                ).mappings().one()
                assert privs["s"] is True and privs["i"] is True and privs["u"] is True
                assert privs["d"] is False

            for tbl in ("user_alert_deliveries", "user_alert_acknowledgements"):
                privs = (
                    await conn.execute(
                        text(
                            "SELECT "
                            "has_table_privilege('smip_app', :t, 'SELECT') AS s, "
                            "has_table_privilege('smip_app', :t, 'INSERT') AS i, "
                            "has_table_privilege('smip_app', :t, 'UPDATE') AS u, "
                            "has_table_privilege('smip_app', :t, 'DELETE') AS d"
                        ),
                        {"t": tbl},
                    )
                ).mappings().one()
                assert privs["s"] is True and privs["i"] is True
                assert privs["u"] is False and privs["d"] is False

            async with session_factory(bind=conn) as session:
                _, w_a = generate_test_solana_keypair()
                _, w_b = generate_test_solana_keypair()
                user_a = await users_repo.create_user(session, wallet_address=w_a, role="subscriber")
                user_b = await users_repo.create_user(session, wallet_address=w_b, role="subscriber")

                # 2. Active session without user_id rejected by DB CHECK.
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        session.add(
                            AdminAuthSession(
                                user_id=None,
                                token_hash=f"hash-{uuid.uuid4()}",
                                csrf_token="csrf",
                                wallet_address=w_a,
                                issued_at=now,
                                expires_at=now + timedelta(hours=1),
                                revoked_at=None,
                            )
                        )
                        await session.flush()

                # 3. Private AiReport without owner_user_id rejected by DB CHECK.
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        session.add(
                            AiReport(
                                scope_type="ecosystem",
                                report_type="onchain_activity",
                                visibility="private",
                                owner_user_id=None,
                                title="Orphan private report",
                                report_json={},
                                model_name="test",
                            )
                        )
                        await session.flush()

                # 4. Composite tenant FKs block cross-tenant alert delivery & acknowledgement.
                ev = IntelligenceEvent(
                    event_type="pool_volume_spike",
                    severity="warning",
                    title="Test event",
                    dedupe_key=f"v26-c1:{uuid.uuid4()}",
                    detected_at=now,
                )
                session.add(ev)
                rule_a = UserAlertRule(user_id=user_a.id, event_types=["pool_volume_spike"])
                session.add(rule_a)
                await session.flush()

                # Cross-tenant delivery (user_b referencing user_a's rule) MUST fail!
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        session.add(
                            UserAlertDelivery(
                                user_id=user_b.id,
                                rule_id=rule_a.id,
                                intelligence_event_id=ev.id,
                            )
                        )
                        await session.flush()

                # Valid delivery owned by user_a succeeds.
                deliv_a = UserAlertDelivery(
                    user_id=user_a.id,
                    rule_id=rule_a.id,
                    intelligence_event_id=ev.id,
                )
                session.add(deliv_a)
                await session.flush()

                # Cross-tenant acknowledgement (user_b acknowledging user_a's delivery) MUST fail!
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        session.add(
                            UserAlertAcknowledgement(
                                delivery_id=deliv_a.id,
                                user_id=user_b.id,
                            )
                        )
                        await session.flush()

                ack_a = UserAlertAcknowledgement(delivery_id=deliv_a.id, user_id=user_a.id)
                session.add(ack_a)
                await session.flush()

                # 5. Append-only UPDATE/DELETE rejected on both alert tables for smip_app.
                with pytest.raises((ProgrammingError, DBAPIError)):
                    async with session.begin_nested():
                        await session.execute(
                            text("UPDATE user_alert_deliveries SET matched_snapshot = '{}'::jsonb WHERE id = :id"),
                            {"id": deliv_a.id},
                        )
                with pytest.raises((ProgrammingError, DBAPIError)):
                    async with session.begin_nested():
                        await session.execute(
                            text("DELETE FROM user_alert_deliveries WHERE id = :id"),
                            {"id": deliv_a.id},
                        )
                with pytest.raises((ProgrammingError, DBAPIError)):
                    async with session.begin_nested():
                        await session.execute(
                            text("DELETE FROM user_alert_acknowledgements WHERE id = :id"),
                            {"id": ack_a.id},
                        )

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_6_multiuser_auth_role_enforcement_deactivation_and_admin_mgmt() -> None:
    """End-to-end live PostgreSQL test of bootstrap reconciliation, subscriber login,
    live role changes, immediate deactivation invalidation, and bootstrap admin protection.
    """
    live_settings = get_database_settings()
    if live_settings.database_url is None:
        pytest.skip("DATABASE_URL not configured")

    test_settings, admin_priv, admin_wallet = build_test_admin_settings(
        database_url=live_settings.database_url
    )
    sub_priv, sub_wallet = generate_test_solana_keypair()
    unauth_priv, unauth_wallet = generate_test_solana_keypair()

    engine = create_engine_from_url(live_settings.database_url.get_secret_value())
    app = create_app(engine=engine, settings=test_settings)
    app.state.engine = engine
    app.state.session_factory = create_session_factory(engine)
    app.state.settings = test_settings

    try:
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as admin_client,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as sub_client,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as public_client,
        ):
            # 1. Bootstrap admin first-run provisioning & repeated reconciliation.
            await authenticate_admin_client(
                admin_client, priv_key=admin_priv, wallet_address=admin_wallet
            )
            s_resp = await admin_client.get("/api/v1/auth/session")
            assert s_resp.status_code == 200
            admin_session = s_resp.json()
            assert admin_session["authenticated"] is True
            assert admin_session["role"] == "admin"
            bootstrap_admin_id = admin_session["user_id"]
            assert bootstrap_admin_id is not None

            # Repeated reconciliation is idempotent (same user_id).
            async with app.state.session_factory() as db:
                reconciled = await users_repo.reconcile_bootstrap_admin(
                    db, admin_wallet_address=admin_wallet
                )
                await db.commit()
                assert str(reconciled.id) == bootstrap_admin_id

            # 2. Unallowlisted wallet is rejected with 403 on verify.
            ch = (
                await public_client.post(
                    "/api/v1/auth/challenge",
                    json={"wallet_address": unauth_wallet},
                    headers={"Origin": TEST_ORIGIN},
                )
            ).json()
            unauth_v = await public_client.post(
                "/api/v1/auth/verify",
                json={
                    "challenge_id": ch["challenge_id"],
                    "wallet_address": unauth_wallet,
                    "signature": sign_message_b58(unauth_priv, ch["message"]),
                },
                headers={"Origin": TEST_ORIGIN},
            )
            assert unauth_v.status_code == 403

            # 3. Admin creates allowlisted subscriber (CSRF enforced).
            no_csrf = await admin_client.post(
                "/api/v1/admin/users",
                json={"wallet_address": sub_wallet, "role": "subscriber", "display_label": "Alice"},
                headers={"X-CSRF-Token": "invalid"},
            )
            assert no_csrf.status_code == 403

            created_resp = await admin_client.post(
                "/api/v1/admin/users",
                json={"wallet_address": sub_wallet, "role": "subscriber", "display_label": "Alice"},
            )
            assert created_resp.status_code == 201, created_resp.text
            sub_user = created_resp.json()
            sub_user_id = sub_user["id"]
            assert sub_user["role"] == "subscriber"
            assert sub_user["is_active"] is True

            # Duplicate wallet rejected with 409.
            dup_resp = await admin_client.post(
                "/api/v1/admin/users",
                json={"wallet_address": sub_wallet, "role": "subscriber"},
            )
            assert dup_resp.status_code == 409

            # 4. Bootstrap admin protection: cannot deactivate or demote configured bootstrap admin.
            prot_deact = await admin_client.post(
                f"/api/v1/admin/users/{bootstrap_admin_id}/deactivate"
            )
            assert prot_deact.status_code == 403
            prot_demote = await admin_client.patch(
                f"/api/v1/admin/users/{bootstrap_admin_id}",
                json={"role": "subscriber"},
            )
            assert prot_demote.status_code == 403

            # 5. Subscriber authenticates via same SIWS flow and receives role='subscriber'.
            await authenticate_admin_client(
                sub_client, priv_key=sub_priv, wallet_address=sub_wallet
            )
            sub_sess = (await sub_client.get("/api/v1/auth/session")).json()
            assert sub_sess["authenticated"] is True
            assert sub_sess["role"] == "subscriber"
            assert sub_sess["user_id"] == sub_user_id

            # Subscriber is forbidden (403) from admin-only endpoints.
            assert (await sub_client.get("/api/v1/admin/users")).status_code == 403
            assert (await sub_client.get("/api/v1/reports/publishing/telegram/status")).status_code == 403

            # 6. Live database role enforcement: promote subscriber -> admin takes effect immediately!
            promo_resp = await admin_client.patch(
                f"/api/v1/admin/users/{sub_user_id}",
                json={"role": "admin", "display_label": "Alice (Admin)"},
            )
            assert promo_resp.status_code == 200
            assert (await sub_client.get("/api/v1/auth/session")).json()["role"] == "admin"
            assert (await sub_client.get("/api/v1/admin/users")).status_code == 200

            # Demote back to subscriber -> immediately loses admin access!
            demote_resp = await admin_client.patch(
                f"/api/v1/admin/users/{sub_user_id}",
                json={"role": "subscriber"},
            )
            assert demote_resp.status_code == 200
            assert (await sub_client.get("/api/v1/admin/users")).status_code == 403

            # 7. Deactivating subscriber immediately revokes active sessions & locks out session.
            deact_resp = await admin_client.post(f"/api/v1/admin/users/{sub_user_id}/deactivate")
            assert deact_resp.status_code == 200
            assert deact_resp.json()["user"]["is_active"] is False
            assert deact_resp.json()["revoked_sessions_count"] >= 1

            sub_after_deact = (await sub_client.get("/api/v1/auth/session")).json()
            assert sub_after_deact["authenticated"] is False
            assert sub_after_deact["role"] == "public"

            # Reactivation succeeds and allows listing.
            react_resp = await admin_client.post(f"/api/v1/admin/users/{sub_user_id}/reactivate")
            assert react_resp.status_code == 200
            assert react_resp.json()["is_active"] is True

            # 8. Public editorial homepage remains accessible without login.
            pub_resp = await public_client.get("/api/v1/editorial/homepage")
            assert pub_resp.status_code == 200

    finally:
        # Clean up only ephemeral test sessions/challenges/users (via migrator or deactivate?
        # Wait: smip_app cannot DELETE from users, so leave test users deactivated or clean via migrator).
        if live_settings.database_migration_url is not None:
            mig_engine = create_engine_from_url(
                live_settings.database_migration_url.get_secret_value()
            )
            try:
                async with mig_engine.begin() as mconn:
                    await mconn.execute(
                        text(
                            "DELETE FROM admin_auth_sessions WHERE wallet_address IN (:w1, :w2, :w3)"
                        ),
                        {"w1": admin_wallet, "w2": sub_wallet, "w3": unauth_wallet},
                    )
                    await mconn.execute(
                        text(
                            "DELETE FROM admin_auth_challenges WHERE wallet_address IN (:w1, :w2, :w3)"
                        ),
                        {"w1": admin_wallet, "w2": sub_wallet, "w3": unauth_wallet},
                    )
                    await mconn.execute(
                        text("DELETE FROM users WHERE wallet_address IN (:w1, :w2, :w3)"),
                        {"w1": admin_wallet, "w2": sub_wallet, "w3": unauth_wallet},
                    )
            finally:
                await mig_engine.dispose()
        await engine.dispose()
