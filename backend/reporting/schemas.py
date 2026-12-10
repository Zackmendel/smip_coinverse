"""Typed schemas and deterministic integrity validators for SMIP AI research reports."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Literal
import uuid
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.ingestion.timestamps import require_utc_datetime

ReportScope = Literal["market", "asset", "pool"]
ReportFreshness = Literal["current", "historical_stale"]
NumericUnit = Literal["usd", "percent", "count", "ratio", "tokens"]

# Explicit Decimal display-rounding tolerances (never converted to float)
USD_MIN_ABS_TOLERANCE = Decimal("0.01")
USD_REL_TOLERANCE = Decimal("0.0005")  # 0.05% max display rounding
PERCENT_ABS_TOLERANCE = Decimal("0.01")  # 2 decimal places
RATIO_MIN_ABS_TOLERANCE = Decimal("0.0001")
RATIO_REL_TOLERANCE = Decimal("0.0005")

_FINANCIAL_LITERAL_PATTERN = re.compile(r"(\$[0-9]|-?[0-9]+(?:\.[0-9]+)?%)")
_PRESENT_MARKET_PHRASES: tuple[str, ...] = (
    "currently trading",
    "is currently",
    "are currently",
    "right now",
    "as of today",
)


class ReportValidationError(ValueError):
    """Raised when a generated AI report fails structural, freshness, or numeric-claim validation."""


class ReportGenerationError(RuntimeError):
    """Raised when Gemini fails to return a valid structured report."""


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """Single bounded, normalized evidence record supplied to Gemini and persisted in report_evidence."""

    evidence_id: str
    evidence_type: str
    source: str
    record_id: str
    observed_at: datetime | None
    ingested_at: datetime | None
    ingestion_run_id: uuid.UUID | None
    raw_api_response_id: int | None
    source_url: str | None
    snapshot: dict[str, Any]

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "evidence_type": self.evidence_type,
            "source": self.source,
            "record_id": self.record_id,
            "raw_api_response_id": self.raw_api_response_id,
            "observed_at": self.observed_at.isoformat() if self.observed_at else None,
            "source_url": self.source_url,
            "data": self.snapshot,
        }


@dataclass(frozen=True, slots=True)
class EvidencePackage:
    """Deterministic, bounded evidence bundle selected from PostgreSQL."""

    scope: ReportScope
    as_of: datetime
    subject_label: str
    asset_id: uuid.UUID | None
    pool_id: uuid.UUID | None
    items: tuple[EvidenceItem, ...]
    data_gaps: tuple[str, ...]
    report_freshness: ReportFreshness = "current"
    latest_evidence_at: datetime | None = None
    earliest_evidence_at: datetime | None = None

    @property
    def valid_evidence_ids(self) -> frozenset[str]:
        return frozenset(item.evidence_id for item in self.items)

    def to_prompt_payload(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "subject": self.subject_label,
            "report_freshness": self.report_freshness,
            "as_of": self.as_of.isoformat(),
            "earliest_evidence_at": self.earliest_evidence_at.isoformat() if self.earliest_evidence_at else None,
            "latest_evidence_at": self.latest_evidence_at.isoformat() if self.latest_evidence_at else None,
            "data_gaps_and_caveats": list(self.data_gaps),
            "evidence_items": [item.to_prompt_dict() for item in self.items],
        }


class NumericClaim(BaseModel):
    """Structured financial/quantitative claim validated deterministically against a cited snapshot field."""

    model_config = ConfigDict(extra="forbid")

    metric: str = Field(min_length=1)
    value: Decimal
    unit: NumericUnit
    evidence_id: str = Field(min_length=1)
    evidence_field: str = Field(min_length=1)

    @field_validator("value", mode="before")
    @classmethod
    def _reject_float_and_parse_decimal(cls, raw: Any) -> Decimal:
        if isinstance(raw, bool) or isinstance(raw, float):
            raise ValueError(f"NumericClaim.value must be a Decimal string or int, not {type(raw).__name__}")
        try:
            dec = raw if isinstance(raw, Decimal) else Decimal(str(raw).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid Decimal value: {raw!r}") from exc
        if not dec.is_finite():
            raise ValueError(f"Non-finite Decimal value: {raw!r}")
        return dec


class ReportObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    statement: str = Field(min_length=5)
    classification: Literal["fact", "interpretation"]
    evidence_ids: list[str] = Field(min_length=1)
    numeric_claims: list[NumericClaim] = Field(default_factory=list)


class GeneratedReportContent(BaseModel):
    """Strict structured JSON schema required from Gemini report generation."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=5, max_length=240)
    scope: ReportScope
    report_freshness: ReportFreshness = "current"
    generated_at: datetime
    as_of: datetime
    executive_summary: str = Field(min_length=10)
    market_conditions: str = Field(min_length=10)
    key_observations: list[ReportObservation] = Field(default_factory=list)
    positive_developments: list[ReportObservation] = Field(default_factory=list)
    risk_factors: list[ReportObservation] = Field(default_factory=list)
    intelligence_events: list[ReportObservation] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"]
    evidence_references: list[str] = Field(default_factory=list)

    @field_validator("generated_at", "as_of")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        return require_utc_datetime(value, field_name="report timestamp")


def _parse_snapshot_decimal(raw: Any, *, evidence_id: str, field: str) -> Decimal:
    if raw is None or isinstance(raw, bool) or isinstance(raw, float):
        raise ReportValidationError(
            f"Evidence {evidence_id} field {field!r} is not a valid Decimal value ({raw!r})."
        )
    try:
        dec = raw if isinstance(raw, Decimal) else Decimal(str(raw).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ReportValidationError(
            f"Evidence {evidence_id} field {field!r} could not be parsed as Decimal ({raw!r})."
        ) from exc
    if not dec.is_finite():
        raise ReportValidationError(f"Evidence {evidence_id} field {field!r} is non-finite.")
    return dec


def _decimal_within_tolerance(claimed: Decimal, expected: Decimal, unit: NumericUnit) -> bool:
    diff = abs(claimed - expected)
    if unit == "count":
        return diff == Decimal("0")
    if unit == "percent":
        return diff <= PERCENT_ABS_TOLERANCE
    if unit == "usd":
        tol = max(USD_MIN_ABS_TOLERANCE, abs(expected) * USD_REL_TOLERANCE)
        return diff <= tol
    # ratio | tokens
    tol = max(RATIO_MIN_ABS_TOLERANCE, abs(expected) * RATIO_REL_TOLERANCE)
    return diff <= tol


def _validate_numeric_claim(claim: NumericClaim, items_by_id: dict[str, EvidenceItem]) -> None:
    item = items_by_id.get(claim.evidence_id)
    if item is None:
        raise ReportValidationError(
            f"NumericClaim for {claim.metric!r} cites unknown evidence_id {claim.evidence_id!r}."
        )
    if claim.evidence_field not in item.snapshot:
        raise ReportValidationError(
            f"NumericClaim for {claim.metric!r} references missing field {claim.evidence_field!r} "
            f"on evidence {claim.evidence_id!r}."
        )
    expected = _parse_snapshot_decimal(
        item.snapshot[claim.evidence_field],
        evidence_id=claim.evidence_id,
        field=claim.evidence_field,
    )
    if not _decimal_within_tolerance(claim.value, expected, claim.unit):
        raise ReportValidationError(
            f"NumericClaim mismatch for {claim.metric!r} ({claim.unit}) on {claim.evidence_id}.{claim.evidence_field}: "
            f"claimed {claim.value} vs. evidence {expected}."
        )


def validate_report_against_evidence(
    report: GeneratedReportContent,
    package: EvidencePackage,
) -> list[str]:
    """Deterministically validate scope, freshness rules, evidence IDs, and structured numeric claims.

    Returns the deduplicated sorted list of cited evidence IDs.
    """
    if report.scope != package.scope:
        raise ReportValidationError(
            f"Report scope {report.scope!r} does not match requested scope {package.scope!r}."
        )

    if report.report_freshness != package.report_freshness:
        raise ReportValidationError(
            f"Report freshness {report.report_freshness!r} does not match deterministic "
            f"evidence freshness {package.report_freshness!r}."
        )

    # Freshness & stale-evidence guardrails
    if package.report_freshness == "historical_stale":
        if report.confidence != "low":
            raise ReportValidationError(
                f"Historically stale reports must have confidence='low', got {report.confidence!r}."
            )
        if package.latest_evidence_at is not None and report.as_of > package.latest_evidence_at:
            raise ReportValidationError(
                f"Stale report as_of ({report.as_of.isoformat()}) cannot be newer than "
                f"latest evidence timestamp ({package.latest_evidence_at.isoformat()})."
            )
        texts_to_check = [report.executive_summary, report.market_conditions]
        for section in (
            report.key_observations,
            report.positive_developments,
            report.risk_factors,
            report.intelligence_events,
        ):
            texts_to_check.extend(obs.statement for obs in section)
        combined_lower = " ".join(texts_to_check).lower()
        for phrase in _PRESENT_MARKET_PHRASES:
            if phrase in combined_lower:
                raise ReportValidationError(
                    f"Historically stale report must not present stale observations as current "
                    f"(found phrase {phrase!r})."
                )

    items_by_id = {item.evidence_id: item for item in package.items}
    supplied = package.valid_evidence_ids
    cited: set[str] = set(report.evidence_references)

    for section in (
        report.key_observations,
        report.positive_developments,
        report.risk_factors,
        report.intelligence_events,
    ):
        for obs in section:
            cited.update(obs.evidence_ids)
            for claim in obs.numeric_claims:
                if claim.evidence_id not in obs.evidence_ids:
                    raise ReportValidationError(
                        f"NumericClaim evidence_id {claim.evidence_id!r} must also appear in "
                        f"observation.evidence_ids ({obs.evidence_ids})."
                    )
                _validate_numeric_claim(claim, items_by_id)

            if obs.classification == "fact" and _FINANCIAL_LITERAL_PATTERN.search(obs.statement):
                if not obs.numeric_claims:
                    raise ReportValidationError(
                        f"Factual observation stating financial figures must include structured "
                        f"numeric_claims for deterministic validation: {obs.statement!r}"
                    )

    unknown = sorted(cited - supplied)
    if unknown:
        raise ReportValidationError(
            f"Report referenced unknown evidence_ids not supplied in evidence package: {unknown}"
        )

    if package.items and not report.key_observations:
        raise ReportValidationError(
            "Report must include at least one evidence-backed key_observation when evidence is supplied."
        )

    return sorted(cited)
