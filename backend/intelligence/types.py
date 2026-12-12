"""Shared typed structures for deterministic intelligence detection."""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any
import uuid

from backend.ingestion.serialization import to_jsonb_safe
from backend.ingestion.timestamps import require_utc_datetime

ALLOWED_SIGNIFICANCE_TIERS: frozenset[str] = frozenset(
    {"detected_condition", "meaningful_event", "report_worthy"}
)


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
    significance_score: Decimal | None = None
    significance_tier: str | None = None
    rule_version: str = "v1"
    observation_window_start: datetime | None = None
    observation_window_end: datetime | None = None
    event_group_key: str | None = None
    confidence_meta: dict[str, Any] = field(default_factory=dict)

    def to_db_values(self) -> dict[str, Any]:
        if self.severity not in ("info", "warning", "critical"):
            raise ValueError(f"Invalid severity: {self.severity!r}")
        if self.significance_tier is not None and self.significance_tier not in ALLOWED_SIGNIFICANCE_TIERS:
            raise ValueError(f"Invalid significance_tier: {self.significance_tier!r}")
        if self.significance_score is not None and (
            self.significance_score < Decimal("0") or self.significance_score > Decimal("100")
        ):
            raise ValueError(
                f"significance_score must be between 0 and 100 (got {self.significance_score})."
            )
        utc_detected = require_utc_datetime(self.detected_at, field_name="detected_at")
        win_start = (
            require_utc_datetime(self.observation_window_start, field_name="observation_window_start")
            if self.observation_window_start is not None
            else None
        )
        win_end = (
            require_utc_datetime(self.observation_window_end, field_name="observation_window_end")
            if self.observation_window_end is not None
            else None
        )
        if win_start is not None and win_end is not None and win_end < win_start:
            raise ValueError("observation_window_end must be >= observation_window_start.")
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
            "significance_score": self.significance_score,
            "significance_tier": self.significance_tier,
            "rule_version": self.rule_version,
            "observation_window_start": win_start,
            "observation_window_end": win_end,
            "event_group_key": self.event_group_key,
            "confidence_meta": to_jsonb_safe(self.confidence_meta),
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
