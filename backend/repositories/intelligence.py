"""Idempotent persistence repository for deterministic intelligence events.

Uses `ON CONFLICT (dedupe_key) DO NOTHING` so reprocessing identical observations
never overwrites historical event evidence (`metrics_json`, `detected_at`,
`created_at`).
"""

import uuid
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.intelligence.types import DetectedEvent
from backend.models.intelligence import IntelligenceEvent


async def insert_intelligence_event_idempotent(
    session: AsyncSession,
    event: DetectedEvent,
) -> tuple[uuid.UUID | None, bool]:
    """Insert an IntelligenceEvent if its dedupe_key does not already exist.

    Returns `(event_id, created)`:
    - `(uuid, True)` when a new event row was inserted.
    - `(None, False)` when an existing event with the same `dedupe_key` was
      preserved untouched (deduplicated).
    """
    stmt = (
        pg_insert(IntelligenceEvent)
        .values(**event.to_db_values())
        .on_conflict_do_nothing(index_elements=[IntelligenceEvent.dedupe_key])
        .returning(IntelligenceEvent.id)
    )
    result = await session.execute(stmt)
    inserted_id = result.scalar_one_or_none()
    if inserted_id is None:
        return None, False
    return inserted_id, True
