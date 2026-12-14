"""Polymorphic evidence reference validation and immutable snapshot persistence.

Validation protocol for report_evidence:
1. Database CHECK constraints enforce that evidence_type is in ALLOWED_EVIDENCE_TYPES,
   internal evidence types supply a non-null record_id, and external_reference rows
   supply a non-null source_url.
2. Before inserting a ReportEvidence row, validate_evidence_reference() resolves the
   target SQLAlchemy model from EVIDENCE_MODEL_MAP, parses record_id into the target
   table's primary key type (UUID or int), and executes a parameterized existence query.
3. The caller persists a structured immutable copy of the underlying data in
   evidence_snapshot (JSONB), together with observed_at, ingested_at, and
   ingestion_run_id, so historical reports remain auditable even if source rows change.
"""

from datetime import datetime
from typing import Any, Callable
import uuid
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.intelligence import ALLOWED_EVIDENCE_TYPES, AiReport, IntelligenceEvent, ReportEvidence
from backend.models.metrics import MarketSentimentSnapshot, OnchainActivitySnapshot
from backend.models.onchain import NewsItem, OhlcvCandle, PoolTrade, TokenHolderSnapshot
from backend.models.provenance import IngestionRun, RawApiResponse
from backend.models.snapshots import PoolSnapshot, TokenMarketSnapshot


def _parse_int_id(raw: str) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Expected integer record_id, got {raw!r}") from exc


def _parse_uuid_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Expected UUID record_id, got {raw!r}") from exc


EVIDENCE_MODEL_MAP: dict[str, tuple[type[Any], Callable[[str], Any]]] = {
    "ingestion_run": (IngestionRun, _parse_uuid_id),
    "raw_api_response": (RawApiResponse, _parse_int_id),
    "token_market_snapshot": (TokenMarketSnapshot, _parse_int_id),
    "pool_snapshot": (PoolSnapshot, _parse_int_id),
    "ohlcv_candle": (OhlcvCandle, _parse_int_id),
    "pool_trade": (PoolTrade, _parse_int_id),
    "token_holder_snapshot": (TokenHolderSnapshot, _parse_int_id),
    "news_item": (NewsItem, _parse_int_id),
    "intelligence_event": (IntelligenceEvent, _parse_uuid_id),
    "ai_report": (AiReport, _parse_uuid_id),
    "market_sentiment_snapshot": (MarketSentimentSnapshot, _parse_int_id),
    "onchain_activity_snapshot": (OnchainActivitySnapshot, _parse_int_id),
}


async def validate_evidence_reference(
    session: AsyncSession,
    *,
    evidence_type: str,
    record_id: str | None,
    source_url: str | None = None,
) -> None:
    """Validate a polymorphic report_evidence reference against its target table."""
    if evidence_type not in ALLOWED_EVIDENCE_TYPES:
        raise ValueError(f"Unsupported evidence_type: {evidence_type!r}")

    if evidence_type == "external_reference":
        if not source_url:
            raise ValueError("external_reference evidence requires a non-empty source_url.")
        return

    if not record_id:
        raise ValueError(f"Internal evidence_type {evidence_type!r} requires a non-empty record_id.")

    model_cls, pk_parser = EVIDENCE_MODEL_MAP[evidence_type]
    parsed_pk = pk_parser(record_id)
    exists_stmt = select(model_cls.id).where(model_cls.id == parsed_pk).limit(1)
    found = (await session.execute(exists_stmt)).scalar_one_or_none()
    if found is None:
        raise ValueError(
            f"Dangling evidence reference: {evidence_type} with id={record_id!r} does not exist."
        )


async def attach_report_evidence(
    session: AsyncSession,
    *,
    report_id: uuid.UUID,
    evidence_type: str,
    source: str,
    evidence_snapshot: dict[str, Any],
    record_id: str | None = None,
    observed_at: datetime | None = None,
    ingested_at: datetime | None = None,
    ingestion_run_id: uuid.UUID | None = None,
    source_url: str | None = None,
    verify_reference: bool = True,
) -> ReportEvidence:
    """Validate (optional, default True) and persist an immutable ReportEvidence record."""
    if verify_reference:
        await validate_evidence_reference(
            session,
            evidence_type=evidence_type,
            record_id=record_id,
            source_url=source_url,
        )

    item = ReportEvidence(
        report_id=report_id,
        evidence_type=evidence_type,
        source=source,
        record_id=record_id,
        observed_at=observed_at,
        ingested_at=ingested_at,
        ingestion_run_id=ingestion_run_id,
        evidence_snapshot=evidence_snapshot,
        source_url=source_url,
    )
    session.add(item)
    await session.flush()
    return item
