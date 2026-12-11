"""Shared typed structures for deterministic intelligence detection."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
import uuid

from backend.ingestion.serialization import to_jsonb_safe
from backend.ingestion.timestamps import require_utc_datetime


@dataclass(frozen=True, slots=True)
class DetectedEvent:
    """Evidence-backed intelligence event ready for idempotent persistence."""

    event_type: str
    severity: str  # 'info' | 'warning' | 'critical'
    title: str
    summary: str
    metrics: dict[str, Any]
    dedupe_key: str
    detected_at: datetime
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    source: str = "smip_intelligence"

    def to_db_values(self) -> dict[str, Any]:
        if self.severity not in ("info", "warning", "critical"):
            raise ValueError(f"Invalid severity: {self.severity!r}")
        utc_detected = require_utc_datetime(self.detected_at, field_name="detected_at")
        return {
            "asset_id": self.asset_id,
            "pool_id": self.pool_id,
            "event_type": self.event_type,
            "severity": self.severity,
            "title": self.title,
            "summary": self.summary,
            "metrics_json": to_jsonb_safe(self.metrics),
            "source": self.source,
            "dedupe_key": self.dedupe_key,
            "detected_at": utc_detected,
        }


@dataclass(frozen=True, slots=True)
class DetectorOutcome:
    """Result returned by a single pure detector invocation."""

    detector_name: str
    status: str  # 'ok' | 'skipped'
    observations_analyzed: int
    events: tuple[DetectedEvent, ...] = ()
    skip_reason: str | None = None


@dataclass(frozen=True, slots=True)
class IntelligenceRunSummary:
    observations_analyzed: int
    events_created: int
    events_deduplicated: int
    skipped_detectors: tuple[tuple[str, str], ...]
    errors: tuple[str, ...] = ()
    created_event_ids: tuple[uuid.UUID, ...] = ()
