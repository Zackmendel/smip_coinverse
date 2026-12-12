"""Read-only server-assembled editorial homepage and section endpoints (V2.4)."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.deps import get_session
from backend.api.schemas import (
    EditorialHomepageResponse,
    EditorialSectionEnvelope,
)
from backend.repositories import editorial as editorial_repo

router = APIRouter(prefix="/api/v1/editorial", tags=["editorial"])


@router.get(
    "/homepage",
    response_model=EditorialHomepageResponse,
    summary="Server-assembled research-first editorial homepage with per-section readiness envelopes",
    description=(
        "Assembles the 10-section SMIP editorial homepage strictly from persisted PostgreSQL "
        "records. Never exposes unpublished, withheld, or internal reports, and never fabricates "
        "values for empty, stale, unavailable, or not-yet-implemented (V2.5) sections."
    ),
)
async def get_editorial_homepage(
    session: AsyncSession = Depends(get_session),
) -> EditorialHomepageResponse:
    payload = await editorial_repo.assemble_editorial_homepage(session)
    return EditorialHomepageResponse.model_validate(payload)


@router.get(
    "/sections/{section_name}",
    response_model=EditorialSectionEnvelope,
    summary="Query a single editorial homepage section independently",
)
async def get_editorial_section(
    section_name: str,
    session: AsyncSession = Depends(get_session),
) -> EditorialSectionEnvelope:
    if section_name not in editorial_repo.EDITORIAL_SECTION_NAMES:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown editorial section {section_name!r}.",
        )
    payload = await editorial_repo.assemble_editorial_section(session, section_name=section_name)
    return EditorialSectionEnvelope.model_validate(payload)
