"""Focused V2.6-C2 tests: personal watchlists, intelligence feed, alert rules,
deterministic alert matching, append-only acknowledgements, tenant isolation,
and pipeline failure isolation.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.ingestion.runner import IngestionContext
from backend.intelligence.types import IntelligenceRunSummary
from backend.main import create_app
from backend.models.intelligence import IntelligenceEvent
from backend.models.registry import Asset, Pool
from backend.models.workspace import UserAlertRule
from backend.pipeline.alerts import (
    AlertMatchingSummary,
    event_matches_rule,
    match_and_persist_alert_deliveries,
)
from backend.pipeline.orchestrator import run_pipeline_once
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
        pytest.skip("DATABASE_URL or MIGRATOR_DATABASE_URL not configured")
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


# ---------------------------------------------------------------------------
# Unit tests: OpenAPI routes & pure deterministic alert rule matching
# ---------------------------------------------------------------------------


def test_v2_6_c2_workspace_openapi_routes_registered() -> None:
    app = create_app()
    paths = app.openapi()["paths"]
    assert set(paths["/api/v1/workspace/watchlist"].keys()) == {"get", "post"}
    assert set(paths["/api/v1/workspace/watchlist/{watchlist_id}"].keys()) == {"delete"}
    assert set(paths["/api/v1/workspace/feed"].keys()) == {"get"}
    assert set(paths["/api/v1/workspace/alerts/rules"].keys()) == {"get", "post"}
    assert set(paths["/api/v1/workspace/alerts/rules/{rule_id}"].keys()) == {"patch", "delete"}
    assert set(paths["/api/v1/workspace/alerts/deliveries"].keys()) == {"get"}
    assert set(
        paths["/api/v1/workspace/alerts/deliveries/{delivery_id}/acknowledge"].keys()
    ) == {"post"}


def test_event_matches_rule_pure_deterministic_rules() -> None:
    asset_a = uuid.uuid4()
    asset_b = uuid.uuid4()
    pool_a = uuid.uuid4()
    pool_b = uuid.uuid4()

    ev = IntelligenceEvent(
        id=uuid.uuid4(),
        event_type="liquidity_drain",
        severity="warning",
        asset_id=asset_a,
        pool_id=pool_a,
        title="Liquidity Drain",
        significance_score=Decimal("72.50"),
        detected_at=datetime.now(timezone.utc),
    )

    # 1. Asset-scoped rule matches matching asset, rejects other asset
    asset_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        asset_id=asset_a,
        event_types=["liquidity_drain"],
        min_severity="warning",
        min_significance_score=Decimal("72.50"),
        is_enabled=True,
    )
    assert event_matches_rule(event=ev, rule=asset_rule, watched_assets=set(), watched_pools=set()) is True

    other_asset_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        asset_id=asset_b,
        event_types=[],
        min_severity="info",
        is_enabled=True,
    )
    assert event_matches_rule(event=ev, rule=other_asset_rule, watched_assets={asset_a}, watched_pools={pool_a}) is False

    # 2. Pool-scoped rule
    pool_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        pool_id=pool_a,
        event_types=[],
        min_severity="info",
        is_enabled=True,
    )
    assert event_matches_rule(event=ev, rule=pool_rule, watched_assets=set(), watched_pools=set()) is True

    other_pool_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        pool_id=pool_b,
        event_types=[],
        min_severity="info",
        is_enabled=True,
    )
    assert event_matches_rule(event=ev, rule=other_pool_rule, watched_assets=set(), watched_pools={pool_a}) is False

    # 3. Global watchlist rule matches iff event's asset or pool is watched
    global_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        event_types=[],
        min_severity="warning",
        is_enabled=True,
    )
    assert event_matches_rule(event=ev, rule=global_rule, watched_assets=set(), watched_pools=set()) is False
    assert event_matches_rule(event=ev, rule=global_rule, watched_assets={asset_a}, watched_pools=set()) is True
    assert event_matches_rule(event=ev, rule=global_rule, watched_assets=set(), watched_pools={pool_a}) is True

    # 4. Severity threshold
    critical_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        asset_id=asset_a,
        event_types=[],
        min_severity="critical",
        is_enabled=True,
    )
    assert event_matches_rule(event=ev, rule=critical_rule, watched_assets=set(), watched_pools=set()) is False

    # 5. Exact Decimal significance threshold & null score rejection
    strict_sig_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        asset_id=asset_a,
        event_types=[],
        min_severity="info",
        min_significance_score=Decimal("72.51"),
        is_enabled=True,
    )
    assert event_matches_rule(event=ev, rule=strict_sig_rule, watched_assets=set(), watched_pools=set()) is False

    ev_no_score = IntelligenceEvent(
        id=uuid.uuid4(),
        event_type="liquidity_drain",
        severity="critical",
        asset_id=asset_a,
        title="No Score",
        significance_score=None,
        detected_at=datetime.now(timezone.utc),
    )
    assert event_matches_rule(event=ev_no_score, rule=asset_rule, watched_assets=set(), watched_pools=set()) is False

    # 6. Event type filter & disabled rule
    wrong_type_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        asset_id=asset_a,
        event_types=["volume_anomaly_1h"],
        min_severity="info",
        is_enabled=True,
    )
    assert event_matches_rule(event=ev, rule=wrong_type_rule, watched_assets=set(), watched_pools=set()) is False

    disabled_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        asset_id=asset_a,
        event_types=[],
        min_severity="info",
        is_enabled=False,
    )
    assert event_matches_rule(event=ev, rule=disabled_rule, watched_assets=set(), watched_pools=set()) is False


def test_event_matches_rule_prevents_historical_replay_on_create_and_reenable() -> None:
    """New rules and re-enabled rules must not retroactively deliver events detected
    before the rule's creation or re-activation timestamp."""
    asset_id = uuid.uuid4()
    t_create = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)

    new_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        asset_id=asset_id,
        event_types=["liquidity_shift"],
        min_severity="warning",
        is_enabled=True,
        created_at=t_create,
        updated_at=t_create,
    )

    ev_before_create = IntelligenceEvent(
        id=uuid.uuid4(),
        event_type="liquidity_shift",
        severity="critical",
        asset_id=asset_id,
        title="Historical Event Before Rule Creation",
        detected_at=t_create - timedelta(seconds=1),
    )
    ev_at_create = IntelligenceEvent(
        id=uuid.uuid4(),
        event_type="liquidity_shift",
        severity="critical",
        asset_id=asset_id,
        title="Event At Rule Creation",
        detected_at=t_create,
    )
    ev_after_create = IntelligenceEvent(
        id=uuid.uuid4(),
        event_type="liquidity_shift",
        severity="critical",
        asset_id=asset_id,
        title="Event After Rule Creation",
        detected_at=t_create + timedelta(minutes=2),
    )

    assert event_matches_rule(event=ev_before_create, rule=new_rule, watched_assets=set(), watched_pools=set()) is False
    assert event_matches_rule(event=ev_at_create, rule=new_rule, watched_assets=set(), watched_pools=set()) is True
    assert event_matches_rule(event=ev_after_create, rule=new_rule, watched_assets=set(), watched_pools=set()) is True

    # Rule disabled and later re-enabled at t_reenable -> events during disabled window are NOT replayed
    t_reenable = t_create + timedelta(minutes=30)
    reenabled_rule = UserAlertRule(
        user_id=uuid.uuid4(),
        asset_id=asset_id,
        event_types=["liquidity_shift"],
        min_severity="warning",
        is_enabled=True,
        created_at=t_create,
        updated_at=t_reenable,
    )
    ev_during_disabled = IntelligenceEvent(
        id=uuid.uuid4(),
        event_type="liquidity_shift",
        severity="critical",
        asset_id=asset_id,
        title="Event While Rule Disabled",
        detected_at=t_create + timedelta(minutes=15),
    )
    ev_after_reenable = IntelligenceEvent(
        id=uuid.uuid4(),
        event_type="liquidity_shift",
        severity="critical",
        asset_id=asset_id,
        title="Event After Re-enable",
        detected_at=t_reenable + timedelta(minutes=1),
    )

    assert event_matches_rule(event=ev_during_disabled, rule=reenabled_rule, watched_assets=set(), watched_pools=set()) is False
    assert event_matches_rule(event=ev_after_reenable, rule=reenabled_rule, watched_assets=set(), watched_pools=set()) is True


# ---------------------------------------------------------------------------
# Live PostgreSQL integration tests: full C2 API, matching, isolation & pipeline
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_v2_6_c2_watchlist_feed_alerts_and_tenant_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_engine, mig_engine = await _require_live_engines()
    app_sf = create_session_factory(app_engine)
    mig_sf = create_session_factory(mig_engine)

    test_settings, admin_priv, admin_wallet = build_test_admin_settings(
        database_url=SecretStr(_get_live_app_url() or ""),
    )
    sub_a_priv, sub_a_wallet = generate_test_solana_keypair()
    sub_b_priv, sub_b_wallet = generate_test_solana_keypair()

    tag = uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc)

    test_asset_id = uuid.uuid4()
    test_pool_id = uuid.uuid4()
    test_event_both_id = uuid.uuid4()
    test_event_pool_id = uuid.uuid4()
    test_event_unrelated_id = uuid.uuid4()
    test_event_post_both_id = uuid.uuid4()
    test_event_post_pool_id = uuid.uuid4()
    created_user_wallets = [admin_wallet, sub_a_wallet, sub_b_wallet]

    try:
        # Seed isolated test asset, pool, and 3 intelligence events (never mutating real records)
        async with mig_sf() as msession:
            asset = Asset(
                id=test_asset_id,
                symbol=f"T{tag[:4].upper()}",
                name=f"Test Asset {tag}",
                mint_address=f"TestMint{tag}111111111111111111111111111111",
                is_active=True,
                is_watchlist=False,
            )
            pool = Pool(
                id=test_pool_id,
                pool_address=f"TestPool{tag}111111111111111111111111111111",
                network="solana",
                name=f"T{tag[:4].upper()} / USDC",
                monitoring_status="discovered",
                monitoring_tier=None,
            )
            msession.add_all([asset, pool])
            await msession.flush()

            # Event 1 references BOTH test_asset_id and test_pool_id (tests feed deduplication!)
            ev_both = IntelligenceEvent(
                id=test_event_both_id,
                event_type="liquidity_shift",
                severity="critical",
                asset_id=test_asset_id,
                pool_id=test_pool_id,
                title=f"Dual-Target Liquidity Shift {tag}",
                summary="Both watched asset and pool referenced.",
                significance_tier="report_worthy",
                significance_score=Decimal("88.50"),
                dedupe_key=f"test_v26_c2_both_{tag}",
                detected_at=now - timedelta(minutes=5),
            )
            # Event 2 references only test_pool_id (warning)
            ev_pool = IntelligenceEvent(
                id=test_event_pool_id,
                event_type="pool_volume_spike",
                severity="warning",
                asset_id=None,
                pool_id=test_pool_id,
                title=f"Pool Volume Spike {tag}",
                summary="Pool-only event.",
                significance_tier="meaningful_event",
                significance_score=Decimal("55.00"),
                dedupe_key=f"test_v26_c2_pool_{tag}",
                detected_at=now - timedelta(minutes=10),
            )
            # Event 3 unrelated (neither asset nor pool)
            ev_unrelated = IntelligenceEvent(
                id=test_event_unrelated_id,
                event_type="aggregated_price_move_24h",
                severity="info",
                asset_id=None,
                pool_id=None,
                title=f"Unrelated Event {tag}",
                dedupe_key=f"test_v26_c2_unrel_{tag}",
                detected_at=now - timedelta(minutes=1),
            )
            msession.add_all([ev_both, ev_pool, ev_unrelated])
            await msession.commit()

        app = create_app(engine=app_engine, settings=test_settings)
        app.state.engine = app_engine
        app.state.session_factory = app_sf
        app.state.settings = test_settings
        transport = httpx.ASGITransport(app=app)

        # 1. Unauthenticated visitors denied across workspace endpoints
        async with httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as anon:
            for path in (
                "/api/v1/workspace/watchlist",
                "/api/v1/workspace/feed",
                "/api/v1/workspace/alerts/rules",
                "/api/v1/workspace/alerts/deliveries",
            ):
                r = await anon.get(path)
                assert r.status_code == 401

        # 2. Admin adds Subscriber A and Subscriber B to allowlist
        async with httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as admin_client:
            admin_csrf = await authenticate_admin_client(
                admin_client,
                priv_key=admin_priv,
                wallet_address=admin_wallet,
            )
            admin_headers = {"Origin": TEST_ORIGIN, "X-CSRF-Token": admin_csrf}
            for label, wallet in (("Sub A", sub_a_wallet), ("Sub B", sub_b_wallet)):
                r = await admin_client.post(
                    "/api/v1/admin/users",
                    json={"wallet_address": wallet, "display_label": label},
                    headers=admin_headers,
                )
                assert r.status_code == 201, r.text

        # 3. Authenticate Subscriber A & Subscriber B
        async with (
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as client_a,
            httpx.AsyncClient(transport=transport, base_url=TEST_ORIGIN) as client_b,
        ):
            headers_a = await _authenticate_wallet_client(
                client_a, wallet_address=sub_a_wallet, private_key=sub_a_priv
            )
            headers_b = await _authenticate_wallet_client(
                client_b, wallet_address=sub_b_wallet, private_key=sub_b_priv
            )

            # Empty watchlist feed returns watched_targets_count == 0 and empty items
            empty_feed = await client_a.get("/api/v1/workspace/feed")
            assert empty_feed.status_code == 200
            assert empty_feed.headers.get("cache-control") == "no-store"
            assert empty_feed.json()["watched_targets_count"] == 0
            assert empty_feed.json()["items"] == []

            # CSRF enforcement on workspace mutation
            no_csrf = await client_a.post(
                "/api/v1/workspace/watchlist",
                json={"asset_id": str(test_asset_id)},
                headers={"Origin": TEST_ORIGIN},
            )
            assert no_csrf.status_code == 403

            # Validation: exact-one-target & nonexistent target
            both_targets = await client_a.post(
                "/api/v1/workspace/watchlist",
                json={"asset_id": str(test_asset_id), "pool_id": str(test_pool_id)},
                headers=headers_a,
            )
            assert both_targets.status_code == 422

            unknown_asset = await client_a.post(
                "/api/v1/workspace/watchlist",
                json={"asset_id": str(uuid.uuid4())},
                headers=headers_a,
            )
            assert unknown_asset.status_code == 404

            # Add asset and pool to Subscriber A's watchlist
            wl_asset_resp = await client_a.post(
                "/api/v1/workspace/watchlist",
                json={"asset_id": str(test_asset_id), "notes": "Core watch"},
                headers=headers_a,
            )
            assert wl_asset_resp.status_code == 201, wl_asset_resp.text
            wl_asset_id = wl_asset_resp.json()["id"]

            # Duplicate returns 409
            dup_resp = await client_a.post(
                "/api/v1/workspace/watchlist",
                json={"asset_id": str(test_asset_id)},
                headers=headers_a,
            )
            assert dup_resp.status_code == 409

            wl_pool_resp = await client_a.post(
                "/api/v1/workspace/watchlist",
                json={"pool_id": str(test_pool_id)},
                headers=headers_a,
            )
            assert wl_pool_resp.status_code == 201, wl_pool_resp.text

            # Verify global asset.is_watchlist and pool.monitoring_status/tier were NOT mutated
            async with app_sf() as check_session:
                db_asset = await check_session.get(Asset, test_asset_id)
                db_pool = await check_session.get(Pool, test_pool_id)
                assert db_asset is not None and db_asset.is_watchlist is False
                assert db_pool is not None and db_pool.monitoring_status == "discovered"
                assert db_pool.monitoring_tier is None

            # Feed deduplication, chronological ordering, and pagination
            feed_resp = await client_a.get("/api/v1/workspace/feed")
            assert feed_resp.status_code == 200
            feed_data = feed_resp.json()
            assert feed_data["watched_targets_count"] == 2
            returned_ids = [item["id"] for item in feed_data["items"]]
            # ev_both matches BOTH watched asset & pool, but must appear only ONCE, before ev_pool
            assert returned_ids == [str(test_event_both_id), str(test_event_pool_id)]

            feed_page1 = await client_a.get("/api/v1/workspace/feed?limit=1&offset=0")
            assert feed_page1.status_code == 200
            assert len(feed_page1.json()["items"]) == 1
            assert feed_page1.json()["pagination"]["total"] == 2

            # Subscriber B sees empty watchlist & empty feed, and gets 404 deleting A's watchlist item
            assert (await client_b.get("/api/v1/workspace/watchlist")).json()["items"] == []
            cross_del_wl = await client_b.delete(
                f"/api/v1/workspace/watchlist/{wl_asset_id}", headers=headers_b
            )
            assert cross_del_wl.status_code == 404

            # Alert rule validation: unsupported event type rejected with 422
            bad_rule = await client_a.post(
                "/api/v1/workspace/alerts/rules",
                json={"event_types": ["not_a_real_event"], "min_severity": "warning"},
                headers=headers_a,
            )
            assert bad_rule.status_code == 422

            # Create two rules for Subscriber A:
            # Rule 1 (global watchlist, warning+, score >= 50) -> matches ev_both and ev_pool
            rule1_resp = await client_a.post(
                "/api/v1/workspace/alerts/rules",
                json={
                    "event_types": ["liquidity_shift", "pool_volume_spike"],
                    "min_severity": "warning",
                    "min_significance_score": "50.00",
                    "is_enabled": True,
                },
                headers=headers_a,
            )
            assert rule1_resp.status_code == 201, rule1_resp.text
            rule1_id = rule1_resp.json()["id"]

            # Rule 2 (unused rule, will be hard-deleted)
            rule2_resp = await client_a.post(
                "/api/v1/workspace/alerts/rules",
                json={
                    "asset_id": str(test_asset_id),
                    "event_types": ["wallet_owner_concentration"],
                    "min_severity": "critical",
                    "is_enabled": True,
                },
                headers=headers_a,
            )
            assert rule2_resp.status_code == 201
            rule2_id = rule2_resp.json()["id"]

            # Cross-tenant rule PATCH and DELETE return 404 for Subscriber B
            assert (
                await client_b.patch(
                    f"/api/v1/workspace/alerts/rules/{rule1_id}",
                    json={"is_enabled": False},
                    headers=headers_b,
                )
            ).status_code == 404
            assert (
                await client_b.delete(
                    f"/api/v1/workspace/alerts/rules/{rule1_id}", headers=headers_b
                )
            ).status_code == 404

            # Verify historical events detected BEFORE rule1 creation are NOT replayed
            async with app_sf() as match_session:
                hist_sum = await match_and_persist_alert_deliveries(
                    match_session,
                    as_of=now + timedelta(minutes=1),
                    candidate_event_ids=(
                        test_event_both_id,
                        test_event_pool_id,
                        test_event_unrelated_id,
                    ),
                )
                await match_session.commit()
                assert hist_sum.deliveries_created == 0

            assert (await client_a.get("/api/v1/workspace/alerts/deliveries")).json()["items"] == []

            # Seed two post-creation events detected AFTER rule1 creation
            post_ts = datetime.now(timezone.utc) + timedelta(seconds=5)
            async with mig_sf() as msession:
                msession.add_all(
                    [
                        IntelligenceEvent(
                            id=test_event_post_both_id,
                            event_type="liquidity_shift",
                            severity="critical",
                            asset_id=test_asset_id,
                            pool_id=test_pool_id,
                            title=f"Post-Rule Liquidity Shift {tag}",
                            summary="Detected after rule creation.",
                            significance_tier="report_worthy",
                            significance_score=Decimal("88.50"),
                            dedupe_key=f"test_v26_c2_post_both_{tag}",
                            detected_at=post_ts,
                        ),
                        IntelligenceEvent(
                            id=test_event_post_pool_id,
                            event_type="pool_volume_spike",
                            severity="warning",
                            asset_id=None,
                            pool_id=test_pool_id,
                            title=f"Post-Rule Pool Volume Spike {tag}",
                            summary="Detected after rule creation.",
                            significance_tier="meaningful_event",
                            significance_score=Decimal("55.00"),
                            dedupe_key=f"test_v26_c2_post_pool_{tag}",
                            detected_at=post_ts + timedelta(seconds=1),
                        ),
                    ]
                )
                await msession.commit()

            # Run deterministic alert matching twice -> idempotent ON CONFLICT DO NOTHING
            async with app_sf() as match_session:
                sum1 = await match_and_persist_alert_deliveries(
                    match_session,
                    as_of=post_ts + timedelta(minutes=1),
                    candidate_event_ids=(
                        test_event_post_both_id,
                        test_event_post_pool_id,
                    ),
                )
                await match_session.commit()
                assert sum1.deliveries_created >= 2

                sum2 = await match_and_persist_alert_deliveries(
                    match_session,
                    as_of=post_ts + timedelta(minutes=1),
                    candidate_event_ids=(
                        test_event_post_both_id,
                        test_event_post_pool_id,
                    ),
                )
                await match_session.commit()
                assert sum2.deliveries_created == 0
                assert sum2.deliveries_deduplicated >= 2

            # Subscriber A lists deliveries; Subscriber B sees 0
            deliv_a = await client_a.get("/api/v1/workspace/alerts/deliveries")
            assert deliv_a.status_code == 200
            assert deliv_a.headers.get("cache-control") == "no-store"
            items_a = deliv_a.json()["items"]
            assert len(items_a) == 2
            assert all(item["acknowledged"] is False for item in items_a)
            assert (await client_b.get("/api/v1/workspace/alerts/deliveries")).json()["items"] == []

            delivery_id = items_a[0]["id"]

            # Cross-tenant acknowledge returns 404
            cross_ack = await client_b.post(
                f"/api/v1/workspace/alerts/deliveries/{delivery_id}/acknowledge",
                headers=headers_b,
            )
            assert cross_ack.status_code == 404

            # Append-only acknowledge: first created=True, second created=False (idempotent)
            ack1 = await client_a.post(
                f"/api/v1/workspace/alerts/deliveries/{delivery_id}/acknowledge",
                headers=headers_a,
            )
            assert ack1.status_code == 200
            assert ack1.json()["created"] is True
            ack_ts = ack1.json()["acknowledged_at"]

            ack2 = await client_a.post(
                f"/api/v1/workspace/alerts/deliveries/{delivery_id}/acknowledge",
                headers=headers_a,
            )
            assert ack2.status_code == 200
            assert ack2.json()["created"] is False
            assert ack2.json()["acknowledged_at"] == ack_ts

            # Filtered read shows unacknowledged_only=true excludes the acknowledged delivery
            unacked_list = await client_a.get(
                "/api/v1/workspace/alerts/deliveries?unacknowledged_only=true"
            )
            assert unacked_list.status_code == 200
            assert len(unacked_list.json()["items"]) == 1
            assert unacked_list.json()["items"][0]["id"] != delivery_id

            all_after_ack = await client_a.get("/api/v1/workspace/alerts/deliveries")
            assert all_after_ack.status_code == 200
            acked_row = next(
                r for r in all_after_ack.json()["items"] if r["id"] == delivery_id
            )
            assert acked_row["acknowledged"] is True
            assert acked_row["acknowledged_at"] == ack_ts

            # Delete unused Rule 2 -> hard deleted; Delete Rule 1 (has deliveries) -> soft disabled
            del_r2 = await client_a.delete(
                f"/api/v1/workspace/alerts/rules/{rule2_id}", headers=headers_a
            )
            assert del_r2.status_code == 200
            assert del_r2.json()["outcome"] == "deleted"

            del_r1 = await client_a.delete(
                f"/api/v1/workspace/alerts/rules/{rule1_id}", headers=headers_a
            )
            assert del_r1.status_code == 200
            assert del_r1.json()["outcome"] == "disabled"

            rules_after = (await client_a.get("/api/v1/workspace/alerts/rules")).json()["items"]
            assert len(rules_after) == 1
            assert rules_after[0]["id"] == rule1_id
            assert rules_after[0]["is_enabled"] is False

            # Remove watchlist item -> 204
            rm_wl = await client_a.delete(
                f"/api/v1/workspace/watchlist/{wl_asset_id}", headers=headers_a
            )
            assert rm_wl.status_code == 204

    finally:
        # Clean up ONLY ephemeral test records created by this test via migrator role
        async with mig_sf() as msession:
            user_rows = (
                await msession.execute(
                    text("SELECT id FROM users WHERE wallet_address = ANY(:wallets)"),
                    {"wallets": created_user_wallets},
                )
            ).scalars().all()
            if user_rows:
                await msession.execute(
                    text("ALTER TABLE user_alert_acknowledgements DISABLE TRIGGER USER")
                )
                await msession.execute(
                    text("ALTER TABLE user_alert_deliveries DISABLE TRIGGER USER")
                )
                try:
                    await msession.execute(
                        text("DELETE FROM user_alert_acknowledgements WHERE user_id = ANY(:uids)"),
                        {"uids": list(user_rows)},
                    )
                    await msession.execute(
                        text("DELETE FROM user_alert_deliveries WHERE user_id = ANY(:uids)"),
                        {"uids": list(user_rows)},
                    )
                finally:
                    await msession.execute(
                        text("ALTER TABLE user_alert_acknowledgements ENABLE TRIGGER USER")
                    )
                    await msession.execute(
                        text("ALTER TABLE user_alert_deliveries ENABLE TRIGGER USER")
                    )
                await msession.execute(
                    text("DELETE FROM user_alert_rules WHERE user_id = ANY(:uids)"),
                    {"uids": list(user_rows)},
                )
                await msession.execute(
                    text("DELETE FROM user_watchlists WHERE user_id = ANY(:uids)"),
                    {"uids": list(user_rows)},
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
                {"wallets": created_user_wallets},
            )
            await msession.execute(
                text("DELETE FROM intelligence_events WHERE id = ANY(:eids)"),
                {
                    "eids": [
                        test_event_both_id,
                        test_event_pool_id,
                        test_event_unrelated_id,
                        test_event_post_both_id,
                        test_event_post_pool_id,
                    ]
                },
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
async def test_pg_v2_6_c2_pipeline_alert_matching_failure_isolation() -> None:
    """Alert matching exceptions must be isolated and recorded in pipeline metadata
    without failing ingestion or intelligence detection."""
    app_engine, mig_engine = await _require_live_engines()
    app_sf = create_session_factory(app_engine)
    mig_sf = create_session_factory(mig_engine)
    pipeline_run_id = None

    async def _failing_alerts(
        _session_factory,
        *,
        as_of: datetime,
        candidate_event_ids=(),
    ) -> AlertMatchingSummary:
        return AlertMatchingSummary(
            errors=("alert_matching: RuntimeError: simulated_alert_matching_failure",)
        )

    async def _ok_detect(_session_factory, **_kwargs) -> IntelligenceRunSummary:
        return IntelligenceRunSummary(
            observations_analyzed=0,
            events_created=0,
            events_deduplicated=0,
            skipped_detectors=(),
            created_event_ids=(),
            errors=(),
        )

    try:
        dummy_ctx = IngestionContext(
            session_factory=app_sf,
            watchlist=None,  # type: ignore[arg-type]
        )
        result = await run_pipeline_once(
            app_engine,
            app_sf,
            dummy_ctx,
            pipeline_name=f"test_v26_c2_alerts_iso_{uuid.uuid4().hex[:8]}",
            schedule=(),
            job_registry={},
            detect_fn=_ok_detect,
            alerts_fn=_failing_alerts,
            metrics_fn=None,
            lock_key=9_260_002,
        )
        pipeline_run_id = result.pipeline_run_id
        assert result.detection_status == "success"
        assert result.alerts_summary is not None
        assert any("simulated_alert_matching_failure" in err for err in result.alerts_summary.errors)

        async with app_sf() as session:
            row = (
                await session.execute(
                    text("SELECT metadata_json, error_summary FROM pipeline_runs WHERE id = :rid"),
                    {"rid": pipeline_run_id},
                )
            ).mappings().one()
            meta = row["metadata_json"]
            assert "v2_6_alerts" in meta
            assert meta["v2_6_alerts"]["errors_count"] == 1
            assert "simulated_alert_matching_failure" in (row["error_summary"] or "")
    finally:
        if pipeline_run_id is not None:
            async with mig_sf() as msession:
                await msession.execute(
                    text("DELETE FROM pipeline_runs WHERE id = :rid"),
                    {"rid": pipeline_run_id},
                )
                await msession.commit()
        await app_engine.dispose()
        await mig_engine.dispose()
