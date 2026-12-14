"""Focused unit and PostgreSQL tests for recency-based lead edition selection and fallback."""

from datetime import datetime, timedelta, timezone
import uuid
import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import get_database_settings
from backend.db.health import check_database_health
from backend.db.session import create_engine_from_url
from backend.main import create_app
from backend.models.intelligence import AiReport, ReportRelation
from backend.models.workspace import User
from backend.repositories import editorial as editorial_repo


def _make_report(
    *,
    report_type: str,
    slug: str,
    title: str,
    published_at: datetime | None,
    coverage_hours: int = 6,
    visibility: str = "public",
    publication_status: str = "published",
    validation_status: str = "passed",
    owner_user_id: uuid.UUID | None = None,
) -> AiReport:
    return AiReport(
        id=uuid.uuid4(),
        scope_type="ecosystem",
        owner_user_id=owner_user_id,
        report_type=report_type,
        visibility=visibility,
        publication_status=publication_status,
        validation_status=validation_status,
        slug=slug,
        published_at=published_at,
        generated_at=(published_at - timedelta(seconds=30)) if published_at else datetime.now(timezone.utc),
        coverage_start_at=(published_at - timedelta(hours=coverage_hours)) if published_at else None,
        coverage_end_at=published_at,
        title=title,
        report_json={
            "executive_summary": f"Summary for {title}.",
            "confidence": "medium",
            "report_freshness": "current",
            "key_observations": [
                {"classification": "fact", "statement": f"Measured fact for {title}."},
                {"classification": "inference", "statement": f"Inference for {title}."},
            ],
            "limitations": ["Bounded monitored pool coverage."],
        },
        model_name="gemini-2.5-flash-test",
        version=1,
    )


@pytest.mark.asyncio
async def test_lead_edition_prefers_newer_6h_over_older_daily_brief(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 14, 15, 0, 0, tzinfo=timezone.utc)
    older_daily = _make_report(
        report_type="daily_brief",
        slug="daily-brief-2026-12-14",
        title="Solana Daily Brief — Dec 14",
        published_at=now - timedelta(hours=8),
        coverage_hours=24,
    )
    newer_6h = _make_report(
        report_type="market_update_6h",
        slug="market-update-6h-2026-12-14-1200utc",
        title="Solana 6h Market Update — 12:00 UTC",
        published_at=now - timedelta(hours=2),
        coverage_hours=6,
    )

    async def _fake_by_type(_session, report_type: str):
        return {"daily_brief": older_daily, "market_update_6h": newer_6h}.get(report_type)

    async def _no_relations(_session, _report_id):
        return []

    monkeypatch.setattr(editorial_repo, "_latest_public_report_by_type", _fake_by_type)
    monkeypatch.setattr(editorial_repo, "_load_synthesised_related_reports", _no_relations)

    section = await editorial_repo.build_lead_edition_section(None, now_utc=now)  # type: ignore[arg-type]
    assert section["section_status"] == "available"
    assert section["as_of"] == newer_6h.published_at
    assert section["freshness_sla_minutes"] == 12 * 60

    data = section["data"]
    assert data["selection_mode"] == "primary"
    assert data["primary_unavailable_note"] is None
    assert data["lead_edition"]["report_type"] == "market_update_6h"
    assert data["lead_edition"]["slug"] == newer_6h.slug
    assert data["lead_edition"]["published_at"] == newer_6h.published_at
    assert data["lead_edition"]["key_highlights"][0].startswith("Measured fact")
    assert data["previous_edition"] is not None
    assert data["previous_edition"]["report_type"] == "daily_brief"
    assert data["previous_edition"]["slug"] == older_daily.slug


@pytest.mark.asyncio
async def test_lead_edition_prefers_newer_daily_brief_over_older_6h(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 14, 15, 0, 0, tzinfo=timezone.utc)
    newer_daily = _make_report(
        report_type="daily_brief",
        slug="daily-brief-2026-12-14",
        title="Solana Daily Brief — Dec 14",
        published_at=now - timedelta(hours=1),
        coverage_hours=24,
    )
    older_6h = _make_report(
        report_type="market_update_6h",
        slug="market-update-6h-2026-12-14-0600utc",
        title="Solana 6h Market Update — 06:00 UTC",
        published_at=now - timedelta(hours=7),
        coverage_hours=6,
    )

    async def _fake_by_type(_session, report_type: str):
        return {"daily_brief": newer_daily, "market_update_6h": older_6h}.get(report_type)

    async def _no_relations(_session, _report_id):
        return []

    monkeypatch.setattr(editorial_repo, "_latest_public_report_by_type", _fake_by_type)
    monkeypatch.setattr(editorial_repo, "_load_synthesised_related_reports", _no_relations)

    section = await editorial_repo.build_lead_edition_section(None, now_utc=now)  # type: ignore[arg-type]
    assert section["section_status"] == "available"
    assert section["freshness_sla_minutes"] == 36 * 60
    assert section["data"]["selection_mode"] == "primary"
    assert section["data"]["lead_edition"]["report_type"] == "daily_brief"
    assert section["data"]["lead_edition"]["slug"] == newer_daily.slug
    assert section["data"]["previous_edition"]["report_type"] == "market_update_6h"
    assert section["data"]["previous_edition"]["slug"] == older_6h.slug


@pytest.mark.asyncio
async def test_lead_edition_missing_previous_edition_is_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 14, 15, 0, 0, tzinfo=timezone.utc)
    only_6h = _make_report(
        report_type="market_update_6h",
        slug="market-update-6h-solo",
        title="Solana 6h Market Update — Solo",
        published_at=now - timedelta(hours=3),
    )

    async def _fake_by_type(_session, report_type: str):
        return only_6h if report_type == "market_update_6h" else None

    async def _no_relations(_session, _report_id):
        return []

    monkeypatch.setattr(editorial_repo, "_latest_public_report_by_type", _fake_by_type)
    monkeypatch.setattr(editorial_repo, "_load_synthesised_related_reports", _no_relations)

    section = await editorial_repo.build_lead_edition_section(None, now_utc=now)  # type: ignore[arg-type]
    assert section["section_status"] == "available"
    assert section["data"]["selection_mode"] == "primary"
    assert section["data"]["lead_edition"]["slug"] == only_6h.slug
    assert section["data"]["previous_edition"] is None


@pytest.mark.asyncio
async def test_lead_edition_promotes_secondary_fallback_when_no_primary_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 14, 15, 0, 0, tzinfo=timezone.utc)
    secondary = _make_report(
        report_type="market_movers",
        slug="market-movers-2026-12-14-1200utc",
        title="Solana Market Movers — 12:00 UTC",
        published_at=now - timedelta(hours=2),
    )

    async def _no_primary(_session, _report_type: str):
        return None

    async def _fake_secondary(_session):
        return secondary

    async def _no_relations(_session, _report_id):
        return []

    monkeypatch.setattr(editorial_repo, "_latest_public_report_by_type", _no_primary)
    monkeypatch.setattr(editorial_repo, "_latest_public_secondary_report", _fake_secondary)
    monkeypatch.setattr(editorial_repo, "_load_synthesised_related_reports", _no_relations)

    section = await editorial_repo.build_lead_edition_section(None, now_utc=now)  # type: ignore[arg-type]
    assert section["section_status"] == "available"
    assert section["as_of"] == secondary.published_at
    assert section["data"]["selection_mode"] == "secondary_fallback"
    assert section["data"]["lead_edition"]["slug"] == secondary.slug
    assert section["data"]["lead_edition"]["report_type"] == "market_movers"
    assert section["data"]["previous_edition"] is None
    assert "not yet available" in section["data"]["primary_unavailable_note"]


@pytest.mark.asyncio
async def test_lead_edition_empty_state_when_no_eligible_reports_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 14, 15, 0, 0, tzinfo=timezone.utc)

    async def _no_primary(_session, _report_type: str):
        return None

    async def _no_secondary(_session):
        return None

    monkeypatch.setattr(editorial_repo, "_latest_public_report_by_type", _no_primary)
    monkeypatch.setattr(editorial_repo, "_latest_public_secondary_report", _no_secondary)

    section = await editorial_repo.build_lead_edition_section(None, now_utc=now)  # type: ignore[arg-type]
    assert section["section_status"] == "empty"
    assert section["as_of"] is None
    assert section["data"]["selection_mode"] == "empty"
    assert section["data"]["lead_edition"] is None
    assert section["data"]["previous_edition"] is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_editorial_primary_selection_and_visibility_guards_pg() -> None:
    """Verify recency selection, previous-edition highlight, and draft/withheld/private exclusion in PostgreSQL."""
    settings = get_database_settings()
    engine = create_engine_from_url(settings.require_database_url())
    health = await check_database_health(engine)
    if not health.ok:
        await engine.dispose()
        pytest.skip(f"PostgreSQL unavailable: {health.detail}")

    # Use future timestamps relative to real pipeline data so test fixtures cleanly win ordering
    # inside this rolled-back transaction without touching or deleting any existing records.
    base_ts = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=30)
    suffix = uuid.uuid4().hex[:10]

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
                sec = _make_report(
                    report_type="liquidity_watch",
                    slug=f"liq-watch-prim-{suffix}",
                    title="Liquidity Watch Supporting Report",
                    published_at=base_ts - timedelta(minutes=30),
                )
                older_daily = _make_report(
                    report_type="daily_brief",
                    slug=f"daily-brief-prim-{suffix}",
                    title="Solana Daily Brief — Earlier Primary",
                    published_at=base_ts - timedelta(minutes=20),
                    coverage_hours=24,
                )
                newer_6h = _make_report(
                    report_type="market_update_6h",
                    slug=f"market-update-6h-prim-{suffix}",
                    title="Solana 6h Market Update — Newest Primary",
                    published_at=base_ts - timedelta(minutes=5),
                    coverage_hours=6,
                )
                # Newer generated_at than everything, but MUST BE EXCLUDED because withheld / unpublished / private
                withheld_daily = _make_report(
                    report_type="daily_brief",
                    slug=f"daily-brief-withheld-{suffix}",
                    title="Withheld Daily Brief",
                    published_at=None,
                    publication_status="withheld",
                    validation_status="failed",
                )
                withheld_daily.generated_at = base_ts
                draft_6h = _make_report(
                    report_type="market_update_6h",
                    slug=f"market-update-6h-draft-{suffix}",
                    title="Draft 6h Update",
                    published_at=None,
                    publication_status="unpublished",
                    validation_status="passed",
                )
                draft_6h.generated_at = base_ts
                test_user = User(
                    wallet_address=f"PrimTest{suffix}111111111111111111111111",
                    role="subscriber",
                    is_active=True,
                )
                session.add(test_user)
                await session.flush()

                private_daily = _make_report(
                    report_type="daily_brief",
                    slug=f"daily-brief-private-{suffix}",
                    title="Private Daily Brief",
                    published_at=None,
                    visibility="private",
                    publication_status="unpublished",
                    validation_status="passed",
                    owner_user_id=test_user.id,
                )
                private_daily.generated_at = base_ts
                session.add_all([sec, older_daily, newer_6h, withheld_daily, draft_6h, private_daily])
                await session.flush()
                session.add(
                    ReportRelation(
                        report_id=newer_6h.id,
                        relation_type="synthesises_report",
                        related_report_id=sec.id,
                    )
                )
                await session.commit()

            app = create_app(settings=settings)
            app.state.engine = engine
            app.state.session_factory = session_factory
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                resp = await client.get("/api/v1/editorial/homepage")
                assert resp.status_code == 200
                body = resp.json()

                lead_sec = body["lead_edition"]
                assert lead_sec["section_status"] == "available"
                assert lead_sec["data"]["selection_mode"] == "primary"
                assert lead_sec["data"]["lead_edition"]["slug"] == newer_6h.slug
                assert lead_sec["data"]["lead_edition"]["report_type"] == "market_update_6h"
                assert any(
                    r["slug"] == sec.slug for r in lead_sec["data"]["lead_edition"]["related_reports"]
                )
                assert lead_sec["data"]["previous_edition"]["slug"] == older_daily.slug
                assert lead_sec["data"]["previous_edition"]["report_type"] == "daily_brief"

                # Neither lead nor previous edition is duplicated in latest_research,
                # and withheld/draft/private reports never leak anywhere.
                latest_slugs = {item["slug"] for item in (body["latest_research"]["data"] or [])}
                assert newer_6h.slug not in latest_slugs
                assert older_daily.slug not in latest_slugs
                assert withheld_daily.slug not in latest_slugs
                assert draft_6h.slug not in latest_slugs
                assert private_daily.slug not in latest_slugs
                assert sec.slug in latest_slugs

                # Standalone section endpoint works as well
                sec_resp = await client.get("/api/v1/editorial/sections/lead_edition")
                assert sec_resp.status_code == 200
                assert sec_resp.json()["data"]["lead_edition"]["slug"] == newer_6h.slug

            await trans.rollback()
    finally:
        await engine.dispose()
