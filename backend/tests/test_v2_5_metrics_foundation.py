"""Focused V2.5-C1 tests for sentiment & on-chain activity schema, ORM models, repositories, and evidence map."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError

from backend.config import get_database_settings
from backend.db.session import create_engine_from_url, create_session_factory
from backend.models.intelligence import ALLOWED_EVIDENCE_TYPES, AiReport
from backend.models.metrics import (
    ALLOWED_ONCHAIN_ACTIVITY_SCOPES,
    ALLOWED_SENTIMENT_CLASSIFICATIONS,
    ALLOWED_SENTIMENT_CONFIDENCES,
    ALLOWED_SENTIMENT_STATUSES,
    DEFAULT_SENTIMENT_METHODOLOGY_VERSION,
    MarketSentimentSnapshot,
    OnchainActivitySnapshot,
)
from backend.repositories.evidence import (
    EVIDENCE_MODEL_MAP,
    attach_report_evidence,
    validate_evidence_reference,
)
from backend.repositories.metrics import (
    _reject_floats_in_json,
    _require_decimal,
    get_latest_market_sentiment_snapshot,
    get_latest_onchain_activity_snapshot,
    list_market_sentiment_snapshots,
    list_onchain_activity_snapshots,
    persist_market_sentiment_snapshot,
    persist_onchain_activity_snapshot,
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
# Unit tests: ORM metadata, evidence model map, and Decimal-only guards
# ---------------------------------------------------------------------------


def test_orm_metadata_nullability_and_constraints() -> None:
    sentiment_cols = MarketSentimentSnapshot.__table__.columns
    assert sentiment_cols["computed_at"].nullable is False
    assert sentiment_cols["window_start"].nullable is False
    assert sentiment_cols["window_end"].nullable is False
    assert sentiment_cols["methodology_version"].nullable is False
    assert sentiment_cols["status"].nullable is False
    assert sentiment_cols["composite_score"].nullable is True
    assert sentiment_cols["classification"].nullable is True
    assert sentiment_cols["pillar_completeness"].nullable is False
    assert sentiment_cols["confidence"].nullable is False
    assert sentiment_cols["contributing_indicators"].nullable is False
    assert sentiment_cols["coverage_metadata"].nullable is False
    assert sentiment_cols["limitations"].nullable is False

    onchain_cols = OnchainActivitySnapshot.__table__.columns
    assert onchain_cols["computed_at"].nullable is False
    assert onchain_cols["window_start"].nullable is False
    assert onchain_cols["window_end"].nullable is False
    assert onchain_cols["activity_scope"].nullable is False
    assert onchain_cols["source_provider"].nullable is False
    assert onchain_cols["is_exhaustive"].nullable is False
    assert onchain_cols["is_stale"].nullable is False
    assert onchain_cols["metrics_json"].nullable is False
    assert onchain_cols["coverage_metadata"].nullable is False
    assert onchain_cols["limitations"].nullable is False

    assert DEFAULT_SENTIMENT_METHODOLOGY_VERSION == "smip-sentiment-v1.0"
    assert ALLOWED_SENTIMENT_STATUSES == ("computed", "insufficient_data")
    assert ALLOWED_SENTIMENT_CLASSIFICATIONS == (
        "bearish",
        "moderately_bearish",
        "neutral",
        "moderately_bullish",
        "bullish",
    )
    assert ALLOWED_SENTIMENT_CONFIDENCES == ("low", "medium", "high")
    assert ALLOWED_ONCHAIN_ACTIVITY_SCOPES == ("dex_aggregate", "network")


def test_evidence_model_map_registers_v2_5_snapshot_types() -> None:
    assert "market_sentiment_snapshot" in ALLOWED_EVIDENCE_TYPES
    assert "onchain_activity_snapshot" in ALLOWED_EVIDENCE_TYPES
    assert EVIDENCE_MODEL_MAP["market_sentiment_snapshot"][0] is MarketSentimentSnapshot
    assert EVIDENCE_MODEL_MAP["onchain_activity_snapshot"][0] is OnchainActivitySnapshot
    assert EVIDENCE_MODEL_MAP["market_sentiment_snapshot"][1]("42") == 42
    assert EVIDENCE_MODEL_MAP["onchain_activity_snapshot"][1]("99") == 99


def test_decimal_and_json_float_guards() -> None:
    assert _require_decimal(Decimal("55.25"), field_name="composite_score") == Decimal("55.25")
    with pytest.raises(TypeError):
        _require_decimal(55.25, field_name="composite_score")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        _require_decimal(True, field_name="composite_score")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        _require_decimal(Decimal("NaN"), field_name="composite_score")

    _reject_floats_in_json({"total_tps": "3450.12", "sample_count": 5}, field_name="metrics_json")
    with pytest.raises(TypeError):
        _reject_floats_in_json({"nested": {"tps": 3450.12}}, field_name="metrics_json")


# ---------------------------------------------------------------------------
# PostgreSQL integration tests (transactional rollback, zero data mutation)
# ---------------------------------------------------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_sentiment_snapshot_persistence_idempotency_history_and_constraints() -> None:
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    base_ts = datetime(2099, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
    method = "smip-sentiment-v1.0-test-c1"

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            current_user = (await conn.execute(text("SELECT current_user"))).scalar_one()
            assert current_user == "smip_app"

            async with session_factory(bind=conn) as session:
                # 1. Persist computed snapshot with high-precision Decimal.
                snap1, created1 = await persist_market_sentiment_snapshot(
                    session,
                    computed_at=base_ts,
                    window_start=base_ts - timedelta(hours=24),
                    window_end=base_ts,
                    methodology_version=method,
                    status="computed",
                    composite_score=Decimal("63.47123456789012"),
                    classification="moderately_bullish",
                    pillar_completeness=Decimal("0.85"),
                    confidence="medium",
                    contributing_indicators={"buy_transaction_share": "0.58"},
                    coverage_metadata={"is_exhaustive": False, "fresh_pools_observed_count": 12},
                    limitations=["tracked_dex_universe_only"],
                )
                assert created1 is True
                assert snap1.composite_score == Decimal("63.47123456789012")
                assert snap1.pillar_completeness == Decimal("0.85")
                assert snap1.classification == "moderately_bullish"

                # 2. Idempotency: same (methodology_version, window_start, window_end) must NOT overwrite.
                snap1_dup, created_dup = await persist_market_sentiment_snapshot(
                    session,
                    computed_at=base_ts + timedelta(minutes=5),
                    window_start=base_ts - timedelta(hours=24),
                    window_end=base_ts,
                    methodology_version=method,
                    status="computed",
                    composite_score=Decimal("10.00"),
                    classification="bearish",
                    pillar_completeness=Decimal("1.00"),
                    confidence="high",
                )
                assert created_dup is False
                assert snap1_dup.id == snap1.id
                assert snap1_dup.composite_score == Decimal("63.47123456789012")
                assert snap1_dup.classification == "moderately_bullish"

                # 3. Historical preservation: distinct window with insufficient_data status.
                later_ts = base_ts + timedelta(hours=1)
                snap2, created2 = await persist_market_sentiment_snapshot(
                    session,
                    computed_at=later_ts,
                    window_start=later_ts - timedelta(hours=24),
                    window_end=later_ts,
                    methodology_version=method,
                    status="insufficient_data",
                    composite_score=None,
                    classification=None,
                    pillar_completeness=Decimal("0.35"),
                    confidence="low",
                    limitations=["pillar_completeness_below_0_50"],
                )
                assert created2 is True
                assert snap2.id != snap1.id
                assert snap2.composite_score is None
                assert snap2.classification is None

                latest = await get_latest_market_sentiment_snapshot(
                    session, methodology_version=method
                )
                assert latest is not None
                assert latest.id == snap2.id

                rows, total = await list_market_sentiment_snapshots(
                    session,
                    methodology_version=method,
                    start=base_ts,
                    end=later_ts,
                )
                assert total == 2
                assert [r.id for r in rows] == [snap2.id, snap1.id]

                # Bounded range query excludes snap2.
                bounded_rows, bounded_total = await list_market_sentiment_snapshots(
                    session,
                    methodology_version=method,
                    start=base_ts,
                    end=base_ts + timedelta(minutes=30),
                )
                assert bounded_total == 1
                assert [r.id for r in bounded_rows] == [snap1.id]

                # 4. DB CHECK constraints reject invalid states.
                invalid_cases = [
                    # computed with NULL score
                    dict(
                        computed_at=later_ts + timedelta(hours=1),
                        window_start=later_ts,
                        window_end=later_ts + timedelta(hours=1),
                        methodology_version=method,
                        status="computed",
                        composite_score=None,
                        classification="neutral",
                        pillar_completeness=Decimal("1.0"),
                        confidence="high",
                    ),
                    # insufficient_data with non-null score
                    dict(
                        computed_at=later_ts + timedelta(hours=2),
                        window_start=later_ts + timedelta(hours=1),
                        window_end=later_ts + timedelta(hours=2),
                        methodology_version=method,
                        status="insufficient_data",
                        composite_score=Decimal("50.00"),
                        classification=None,
                        pillar_completeness=Decimal("0.30"),
                        confidence="low",
                    ),
                    # insufficient_data with confidence != 'low'
                    dict(
                        computed_at=later_ts + timedelta(hours=3),
                        window_start=later_ts + timedelta(hours=2),
                        window_end=later_ts + timedelta(hours=3),
                        methodology_version=method,
                        status="insufficient_data",
                        composite_score=None,
                        classification=None,
                        pillar_completeness=Decimal("0.30"),
                        confidence="medium",
                    ),
                    # score out of range (> 100)
                    dict(
                        computed_at=later_ts + timedelta(hours=4),
                        window_start=later_ts + timedelta(hours=3),
                        window_end=later_ts + timedelta(hours=4),
                        methodology_version=method,
                        status="computed",
                        composite_score=Decimal("100.01"),
                        classification="bullish",
                        pillar_completeness=Decimal("1.0"),
                        confidence="high",
                    ),
                    # window_end < window_start
                    dict(
                        computed_at=later_ts + timedelta(hours=5),
                        window_start=later_ts + timedelta(hours=6),
                        window_end=later_ts + timedelta(hours=5),
                        methodology_version=method,
                        status="computed",
                        composite_score=Decimal("50.00"),
                        classification="neutral",
                        pillar_completeness=Decimal("1.0"),
                        confidence="high",
                    ),
                ]
                for kwargs in invalid_cases:
                    with pytest.raises(IntegrityError):
                        async with session.begin_nested():
                            await persist_market_sentiment_snapshot(session, **kwargs)

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_onchain_activity_persistence_evidence_and_append_only_guards() -> None:
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    base_ts = datetime(2099, 2, 1, 12, 0, 0, tzinfo=timezone.utc)

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            async with session_factory(bind=conn) as session:
                # 1. Persist dex_aggregate and network snapshots.
                dex_snap, dex_created = await persist_onchain_activity_snapshot(
                    session,
                    computed_at=base_ts,
                    window_start=base_ts - timedelta(hours=24),
                    window_end=base_ts,
                    activity_scope="dex_aggregate",
                    source_provider="geckoterminal_test_c1",
                    is_exhaustive=False,
                    is_stale=False,
                    metrics_json={"buy_transaction_share": "0.54", "total_txns_24h": 4200},
                    coverage_metadata={"fresh_pools_observed_count": 15},
                    limitations=["tracked_dex_universe_only"],
                )
                assert dex_created is True
                assert dex_snap.is_exhaustive is False

                # Idempotency check preserves original metrics_json.
                dex_dup, dex_dup_created = await persist_onchain_activity_snapshot(
                    session,
                    computed_at=base_ts + timedelta(minutes=2),
                    window_start=base_ts - timedelta(hours=24),
                    window_end=base_ts,
                    activity_scope="dex_aggregate",
                    source_provider="geckoterminal_test_c1",
                    metrics_json={"buy_transaction_share": "0.99"},
                )
                assert dex_dup_created is False
                assert dex_dup.id == dex_snap.id
                assert dex_dup.metrics_json["buy_transaction_share"] == "0.54"

                net_snap, net_created = await persist_onchain_activity_snapshot(
                    session,
                    computed_at=base_ts + timedelta(hours=1),
                    window_start=base_ts + timedelta(minutes=55),
                    window_end=base_ts + timedelta(hours=1),
                    activity_scope="network",
                    source_provider="solana_rpc_test_c1",
                    is_exhaustive=False,
                    is_stale=False,
                    metrics_json={
                        "total_tps": "3210.50",
                        "sample_count": 5,
                        "total_sample_period_secs": 300,
                    },
                    limitations=["total_tps_includes_vote_transactions", "non_vote_tps_deferred"],
                )
                assert net_created is True

                latest_net = await get_latest_onchain_activity_snapshot(
                    session,
                    activity_scope="network",
                    source_provider="solana_rpc_test_c1",
                )
                assert latest_net is not None
                assert latest_net.id == net_snap.id

                net_rows, net_total = await list_onchain_activity_snapshots(
                    session,
                    activity_scope="network",
                    source_provider="solana_rpc_test_c1",
                    start=base_ts,
                    end=base_ts + timedelta(hours=2),
                )
                assert net_total == 1
                assert net_rows[0].id == net_snap.id

                # Invalid scope & blank source_provider rejected by DB CHECK constraints.
                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        await persist_onchain_activity_snapshot(
                            session,
                            computed_at=base_ts,
                            window_start=base_ts - timedelta(hours=1),
                            window_end=base_ts,
                            activity_scope="invalid_scope",
                            source_provider="solana_rpc_test_c1",
                        )

                with pytest.raises(IntegrityError):
                    async with session.begin_nested():
                        await persist_onchain_activity_snapshot(
                            session,
                            computed_at=base_ts,
                            window_start=base_ts - timedelta(hours=1),
                            window_end=base_ts,
                            activity_scope="network",
                            source_provider="   ",
                        )

                # 2. Evidence model-map validation & report_evidence attachment.
                sent_snap, _ = await persist_market_sentiment_snapshot(
                    session,
                    computed_at=base_ts,
                    window_start=base_ts - timedelta(hours=24),
                    window_end=base_ts,
                    methodology_version="smip-sentiment-v1.0-ev-test",
                    status="computed",
                    composite_score=Decimal("52.10"),
                    classification="neutral",
                    pillar_completeness=Decimal("1.00"),
                    confidence="high",
                )

                await validate_evidence_reference(
                    session,
                    evidence_type="market_sentiment_snapshot",
                    record_id=str(sent_snap.id),
                )
                await validate_evidence_reference(
                    session,
                    evidence_type="onchain_activity_snapshot",
                    record_id=str(net_snap.id),
                )

                with pytest.raises(ValueError, match="Dangling evidence reference"):
                    await validate_evidence_reference(
                        session,
                        evidence_type="market_sentiment_snapshot",
                        record_id="999999999999",
                    )

                report = AiReport(
                    scope_type="ecosystem",
                    status="draft",
                    report_type="daily_brief",
                    visibility="internal",
                    publication_status="unpublished",
                    validation_status="pending",
                    title="V2.5-C1 Evidence Verification Report",
                    report_json={"summary": "test"},
                    model_name="test-model",
                )
                session.add(report)
                await session.flush()

                ev_sent = await attach_report_evidence(
                    session,
                    report_id=report.id,
                    evidence_type="market_sentiment_snapshot",
                    source="smip_sentiment",
                    record_id=str(sent_snap.id),
                    observed_at=sent_snap.computed_at,
                    evidence_snapshot={"composite_score": "52.10"},
                )
                ev_net = await attach_report_evidence(
                    session,
                    report_id=report.id,
                    evidence_type="onchain_activity_snapshot",
                    source="solana_rpc",
                    record_id=str(net_snap.id),
                    observed_at=net_snap.computed_at,
                    evidence_snapshot={"total_tps": "3210.50"},
                )
                assert ev_sent.id is not None
                assert ev_net.id is not None

                # 3. Verify append-only protections on report_evidence remain strictly enforced for smip_app.
                with pytest.raises((ProgrammingError, DBAPIError)):
                    async with session.begin_nested():
                        await session.execute(
                            text("UPDATE report_evidence SET source = 'tampered' WHERE id = :id"),
                            {"id": ev_sent.id},
                        )

                with pytest.raises((ProgrammingError, DBAPIError)):
                    async with session.begin_nested():
                        await session.execute(
                            text("DELETE FROM report_evidence WHERE id = :id"),
                            {"id": ev_net.id},
                        )

                # 4. Verify smip_app still cannot run DDL on new tables.
                with pytest.raises(ProgrammingError):
                    async with session.begin_nested():
                        await session.execute(text("TRUNCATE TABLE market_sentiment_snapshots"))

            await trans.rollback()
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pg_snapshot_tables_are_append_only_for_smip_app() -> None:
    """Verify smip_app has SELECT/INSERT only and cannot UPDATE or DELETE either V2.5 snapshot table."""
    engine = await _require_live_engine()
    session_factory = create_session_factory(engine)
    base_ts = datetime(2099, 3, 1, 12, 0, 0, tzinfo=timezone.utc)

    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            current_user = (await conn.execute(text("SELECT current_user"))).scalar_one()
            assert current_user == "smip_app"

            # Verify effective PostgreSQL table privileges for smip_app on both tables.
            for table_name in ("market_sentiment_snapshots", "onchain_activity_snapshots"):
                privs = (
                    await conn.execute(
                        text(
                            "SELECT "
                            "has_table_privilege('smip_app', :tbl, 'SELECT') AS can_select, "
                            "has_table_privilege('smip_app', :tbl, 'INSERT') AS can_insert, "
                            "has_table_privilege('smip_app', :tbl, 'UPDATE') AS can_update, "
                            "has_table_privilege('smip_app', :tbl, 'DELETE') AS can_delete, "
                            "has_table_privilege('smip_app', :tbl, 'TRUNCATE') AS can_truncate"
                        ),
                        {"tbl": table_name},
                    )
                ).mappings().one()
                assert privs["can_select"] is True
                assert privs["can_insert"] is True
                assert privs["can_update"] is False
                assert privs["can_delete"] is False
                assert privs["can_truncate"] is False

            async with session_factory(bind=conn) as session:
                # Insert & read both snapshot types via smip_app.
                sent_snap, sent_created = await persist_market_sentiment_snapshot(
                    session,
                    computed_at=base_ts,
                    window_start=base_ts - timedelta(hours=24),
                    window_end=base_ts,
                    methodology_version="smip-sentiment-v1.0-append-only-test",
                    status="computed",
                    composite_score=Decimal("58.25"),
                    classification="moderately_bullish",
                    pillar_completeness=Decimal("1.00"),
                    confidence="high",
                )
                assert sent_created is True
                read_sent = await get_latest_market_sentiment_snapshot(
                    session, methodology_version="smip-sentiment-v1.0-append-only-test"
                )
                assert read_sent is not None and read_sent.id == sent_snap.id

                # Duplicate window returns existing immutable row without modifying it.
                sent_dup, sent_dup_created = await persist_market_sentiment_snapshot(
                    session,
                    computed_at=base_ts + timedelta(minutes=1),
                    window_start=base_ts - timedelta(hours=24),
                    window_end=base_ts,
                    methodology_version="smip-sentiment-v1.0-append-only-test",
                    status="computed",
                    composite_score=Decimal("12.00"),
                    classification="bearish",
                    pillar_completeness=Decimal("0.60"),
                    confidence="low",
                )
                assert sent_dup_created is False
                assert sent_dup.id == sent_snap.id
                assert sent_dup.composite_score == Decimal("58.25")

                onchain_snap, onchain_created = await persist_onchain_activity_snapshot(
                    session,
                    computed_at=base_ts,
                    window_start=base_ts - timedelta(hours=1),
                    window_end=base_ts,
                    activity_scope="network",
                    source_provider="solana_rpc_append_only_test",
                    metrics_json={"total_tps": "3100.00", "sample_count": 5},
                )
                assert onchain_created is True
                read_onchain = await get_latest_onchain_activity_snapshot(
                    session,
                    activity_scope="network",
                    source_provider="solana_rpc_append_only_test",
                )
                assert read_onchain is not None and read_onchain.id == onchain_snap.id

                # Duplicate window returns existing immutable row without modifying it.
                onchain_dup, onchain_dup_created = await persist_onchain_activity_snapshot(
                    session,
                    computed_at=base_ts + timedelta(minutes=1),
                    window_start=base_ts - timedelta(hours=1),
                    window_end=base_ts,
                    activity_scope="network",
                    source_provider="solana_rpc_append_only_test",
                    metrics_json={"total_tps": "9999.00", "sample_count": 1},
                )
                assert onchain_dup_created is False
                assert onchain_dup.id == onchain_snap.id
                assert onchain_dup.metrics_json["total_tps"] == "3100.00"

                # 1. UPDATE on market_sentiment_snapshots rejected.
                with pytest.raises((ProgrammingError, DBAPIError)):
                    async with session.begin_nested():
                        await session.execute(
                            text(
                                "UPDATE market_sentiment_snapshots SET confidence = 'low' WHERE id = :id"
                            ),
                            {"id": sent_snap.id},
                        )

                # 2. DELETE on market_sentiment_snapshots rejected.
                with pytest.raises((ProgrammingError, DBAPIError)):
                    async with session.begin_nested():
                        await session.execute(
                            text("DELETE FROM market_sentiment_snapshots WHERE id = :id"),
                            {"id": sent_snap.id},
                        )

                # 3. UPDATE on onchain_activity_snapshots rejected.
                with pytest.raises((ProgrammingError, DBAPIError)):
                    async with session.begin_nested():
                        await session.execute(
                            text(
                                "UPDATE onchain_activity_snapshots SET is_stale = true WHERE id = :id"
                            ),
                            {"id": onchain_snap.id},
                        )

                # 4. DELETE on onchain_activity_snapshots rejected.
                with pytest.raises((ProgrammingError, DBAPIError)):
                    async with session.begin_nested():
                        await session.execute(
                            text("DELETE FROM onchain_activity_snapshots WHERE id = :id"),
                            {"id": onchain_snap.id},
                        )

            await trans.rollback()
    finally:
        await engine.dispose()
