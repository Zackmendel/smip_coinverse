"""Typed schemas and deterministic numeric/temporal integrity validators for SMIP AI reports."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
from typing import Any, Literal
import uuid
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.ingestion.timestamps import require_utc_datetime
from backend.reporting.taxonomy import ReportScope, ReportType

ReportFreshness = Literal["current", "historical_stale"]
NumericUnit = Literal["usd", "percent", "count", "ratio", "tokens"]

# Centralized deterministic mapping of supported evidence fields -> expected unit.
# Gemini cannot invent fields or override unit compatibility.
EVIDENCE_FIELD_UNITS: dict[str, NumericUnit] = {
    # USD fields
    "aggregated_price_usd": "usd",
    "aggregated_market_price_usd": "usd",
    "aggregated_market_cap_usd": "usd",
    "aggregated_fdv_usd": "usd",
    "aggregated_volume_24h_usd": "usd",
    "pool_base_price_usd": "usd",
    "pool_quote_price_usd": "usd",
    "pool_price_usd": "usd",
    "pool_liquidity_usd": "usd",
    "pool_volume_24h_usd": "usd",
    "pool_volume_1h_usd": "usd",
    "open": "usd",
    "high": "usd",
    "low": "usd",
    "close": "usd",
    "value_usd": "usd",
    "prior_price_usd": "usd",
    "current_price_usd": "usd",
    "baseline_median_volume_usd": "usd",
    "current_volume_usd": "usd",
    "prior_liquidity_usd": "usd",
    "current_liquidity_usd": "usd",
    "abs_change_usd": "usd",
    "buy_volume_usd": "usd",
    "sell_volume_usd": "usd",
    "total_volume_usd": "usd",
    "volume_24h_usd": "usd",
    "liquidity_usd": "usd",
    "max_price_usd": "usd",
    "min_price_usd": "usd",
    "weighted_price_usd": "usd",
    "total_volume_24h_usd": "usd",
    "total_volume_1h_usd": "usd",
    "total_two_sided_liquidity_usd": "usd",
    "matched_liquidity_now_usd": "usd",
    "matched_liquidity_24h_usd": "usd",
    "smip_anomalous_volume_usd": "usd",
    # Percentage fields
    "price_change_24h_pct": "percent",
    "pct_supply": "percent",
    "return_pct": "percent",
    "pct_diff": "percent",
    "pct_change": "percent",
    "top_n_pct_supply": "percent",
    "cross_pool_spread_pct": "percent",
    "price_change_pct": "percent",
    "liquidity_change_pct": "percent",
    "matched_liquidity_change_pct": "percent",
    "epoch_progress_pct": "percent",
    # Exact count fields
    "buys_24h": "count",
    "sells_24h": "count",
    "unique_traders_24h": "count",
    "rank": "count",
    "buy_count": "count",
    "sell_count": "count",
    "trade_count": "count",
    "baseline_candle_count": "count",
    "baseline_trade_count": "count",
    "pool_count": "count",
    "discovered_pools_count": "count",
    "probation_pools_count": "count",
    "eligible_pools_count": "count",
    "monitored_pools_count": "count",
    "inactive_pools_count": "count",
    "excluded_pools_count": "count",
    "buys_24h_count": "count",
    "sells_24h_count": "count",
    "total_txns_24h_count": "count",
    "fresh_pools_observed_count": "count",
    "active_monitored_eligible_pools_total": "count",
    "matched_cohort_pool_count": "count",
    "observed_trade_count": "count",
    "provider_flagged_anomalous_trade_count": "count",
    "smip_anomalous_trade_count": "count",
    "distinct_observed_tx_signers": "count",
    "sample_count": "count",
    "total_sample_period_secs": "count",
    "total_transactions": "count",
    "timestamp_skew_seconds": "count",
    "epoch": "count",
    # Ratio fields
    "spike_ratio": "ratio",
    "imbalance": "ratio",
    "log_return_std": "ratio",
    "volume_to_median_ratio": "ratio",
    "significance_score": "ratio",
    "composite_score": "ratio",
    "pillar_completeness": "ratio",
    "score_change_24h": "ratio",
    "score_change_7d": "ratio",
    "buy_transaction_share": "ratio",
    "total_tps": "ratio",
    "slots_per_second": "ratio",
    # Token quantity fields
    "amount": "tokens",
    "total_supply": "tokens",
    "from_token_amount": "tokens",
    "to_token_amount": "tokens",
}

# Ratio fields that explicitly represent bounded [0, 1] proportions/shares and may be
# displayed in prose as equivalent percentages (e.g., ratio 0.5031 <-> prose "50.31%").
# Non-proportion ratios (spike_ratio, total_tps, composite_score, score_change_24h, etc.)
# are intentionally excluded so arbitrary x100 matches are never accepted.
PERCENT_EQUIVALENT_RATIO_FIELDS: frozenset[str] = frozenset(
    {
        "buy_transaction_share",
        "pillar_completeness",
        "imbalance",
    }
)

_ABBREVIATION_MULTIPLIERS: dict[str, Decimal] = {
    "K": Decimal("1000"),
    "M": Decimal("1000000"),
    "B": Decimal("1000000000"),
    "T": Decimal("1000000000000"),
}

# Patterns stripped before extracting metric numbers from factual prose
_ISO_TIMESTAMP_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?\b"
)
_CLOCK_TIME_RE = re.compile(
    r"\b(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:\s*UTC|Z)?\b",
    re.IGNORECASE,
)
_MONTH_DATE_RE = re.compile(
    r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+\d{1,2}(?:,\s*\d{4})?\b",
    re.IGNORECASE,
)
_BASE58_ADDR_RE = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,64}\b")
_EVIDENCE_ID_RE = re.compile(r"\bEV-\d+\b")
# Strip duration expressions ("24-hour", "6h", "15m", "7d") without stripping uppercase
# financial abbreviations such as "$9.38M" or "$10M".
_TIME_WINDOW_RE = re.compile(
    r"(?<![\d.$])\b\d+\s*(?:-?\s*(?:hour|hours|hr|hrs|minute|minutes|min|mins|day|days|second|seconds|sec|secs)|(?-i:[hmd]))\b",
    re.IGNORECASE,
)
_TOP_N_RE = re.compile(r"\btop[-\s]+\d+\b", re.IGNORECASE)
# Strip SMIP pool monitoring categorical tier labels ("Tier-1", "Tier 1", "Tier-2", "Tier-3")
# without suppressing any quantitative numbers elsewhere in the same sentence.
_TIER_LABEL_RE = re.compile(r"\btier[-\s]+[1-3]\b", re.IGNORECASE)
_METRIC_NUMBER_RE = re.compile(
    r"(?<!\w)"
    r"(?:(?P<sign1>[+-])\s*(?P<curr1>\$|USD\s+)|(?P<curr2>\$|USD\s+)(?P<sign2>[+-])?|(?P<sign3>[+-])?)"
    r"(?P<number>\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:(?P<abbrev>[KMBT])|(?P<suffix>%|x))?"
    r"(?![\w]|\.\d)",
    re.IGNORECASE,
)

_LIVE_MARKET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:is|are)\s+currently\b", re.IGNORECASE),
    re.compile(r"\bcurrently\s+(?:trading|priced|at|holding|showing|standing)\b", re.IGNORECASE),
    re.compile(r"\bright\s+now\b", re.IGNORECASE),
    re.compile(r"\bas\s+of\s+today\b", re.IGNORECASE),
    re.compile(r"\blive\s+market\s+(?:price|conditions|liquidity)\b", re.IGNORECASE),
)


@dataclass(frozen=True, slots=True)
class GeminiUsageMetadata:
    """Provider-reported Gemini token usage metadata (never estimated or invented)."""

    model_name: str
    prompt_token_count: int | None = None
    candidates_token_count: int | None = None
    total_token_count: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_name": self.model_name,
            "prompt_token_count": self.prompt_token_count,
            "candidates_token_count": self.candidates_token_count,
            "total_token_count": self.total_token_count,
        }


class ReportValidationError(ValueError):
    """Raised when a generated AI report fails structural, freshness, temporal, or numeric-claim validation."""


class ReportGenerationError(RuntimeError):
    """Raised when Gemini fails to return a valid structured report."""


def allowed_numeric_fields_for_snapshot(snapshot: Mapping[str, Any]) -> dict[str, NumericUnit]:
    """Return the exact canonical top-level NumericClaim fields and units available on an evidence snapshot."""
    return {
        field: EVIDENCE_FIELD_UNITS[field]
        for field in sorted(snapshot.keys())
        if field in EVIDENCE_FIELD_UNITS and snapshot[field] is not None
    }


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
            "allowed_numeric_fields": allowed_numeric_fields_for_snapshot(self.snapshot),
            "data": self.snapshot,
        }


@dataclass(frozen=True, slots=True)
class ReportRelationCandidate:
    """Deterministic typed-FK relation target collected during evidence selection."""

    relation_type: Literal[
        "synthesises_report",
        "references_event",
        "covers_asset",
        "covers_pool",
        "references_news",
    ]
    related_report_id: uuid.UUID | None = None
    intelligence_event_id: uuid.UUID | None = None
    asset_id: uuid.UUID | None = None
    pool_id: uuid.UUID | None = None
    news_item_id: int | None = None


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
    report_type: ReportType = "legacy_v1"
    coverage_start_at: datetime | None = None
    coverage_end_at: datetime | None = None
    relations: tuple[ReportRelationCandidate, ...] = ()
    custom_instructions: str | None = None

    @property
    def valid_evidence_ids(self) -> frozenset[str]:
        return frozenset(item.evidence_id for item in self.items)

    def to_prompt_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "scope": self.scope,
            "report_type": self.report_type,
            "subject": self.subject_label,
            "report_freshness": self.report_freshness,
            "as_of": self.as_of.isoformat(),
            "earliest_evidence_at": self.earliest_evidence_at.isoformat() if self.earliest_evidence_at else None,
            "latest_evidence_at": self.latest_evidence_at.isoformat() if self.latest_evidence_at else None,
            "data_gaps_and_caveats": list(self.data_gaps),
            "evidence_items": [item.to_prompt_dict() for item in self.items],
        }
        if self.coverage_start_at is not None or self.coverage_end_at is not None:
            payload["reporting_window"] = {
                "coverage_start_at": self.coverage_start_at.isoformat() if self.coverage_start_at else None,
                "coverage_end_at": self.coverage_end_at.isoformat() if self.coverage_end_at else None,
            }
        if self.custom_instructions:
            payload["subscriber_focus_instructions"] = self.custom_instructions
        return payload


class NumericClaim(BaseModel):
    """Structured financial/quantitative claim validated deterministically against a cited snapshot field."""

    model_config = ConfigDict(extra="forbid")

    metric: str = Field(min_length=1)
    value: Decimal
    unit: NumericUnit
    evidence_id: str = Field(min_length=1)
    evidence_field: str = Field(min_length=1)
    display_precision: int | None = Field(default=None, ge=0, le=18)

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

    def effective_display_precision(self) -> int:
        """Return explicit display_precision or infer decimal places from value exponent."""
        if self.display_precision is not None:
            return self.display_precision
        exp = self.value.as_tuple().exponent
        if not isinstance(exp, int):
            return 0
        return max(0, -exp)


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


def max_display_rounding_tolerance(unit: NumericUnit, display_precision: int) -> Decimal:
    """Return exact half-ULP Decimal rounding tolerance for the given unit and decimal places.

    - count: exact match (0 tolerance; display_precision must be 0)
    - usd / percent / ratio / tokens: 0.5 * 10^(-display_precision)
      (e.g., 2 dp -> 0.005, whole dollars 0 dp -> 0.5, 4 dp -> 0.00005)
    """
    if unit == "count":
        return Decimal("0")
    return Decimal("0.5") * (Decimal("10") ** (-display_precision))


def _decimal_places(value: Decimal) -> int:
    exp = value.as_tuple().exponent
    if not isinstance(exp, int):
        return 0
    return max(0, -exp)


def _validate_numeric_claim(claim: NumericClaim, items_by_id: dict[str, EvidenceItem]) -> None:
    if claim.evidence_field not in EVIDENCE_FIELD_UNITS:
        raise ReportValidationError(
            f"NumericClaim for {claim.metric!r} references unsupported evidence_field {claim.evidence_field!r}."
        )

    expected_unit = EVIDENCE_FIELD_UNITS[claim.evidence_field]
    if claim.unit != expected_unit:
        raise ReportValidationError(
            f"NumericClaim unit mismatch for {claim.evidence_field!r}: "
            f"expected {expected_unit!r}, got {claim.unit!r}."
        )

    dp = claim.effective_display_precision()
    if claim.unit == "count":
        if dp != 0 or claim.value != claim.value.to_integral_value():
            raise ReportValidationError(
                f"Count claim for {claim.metric!r} must be an exact integer (display_precision=0), got {claim.value}."
            )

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

    actual_dp = _decimal_places(claim.value)
    if claim.unit != "count" and claim.display_precision is not None and actual_dp > claim.display_precision:
        # When claim.value preserves higher precision than display_precision (e.g. an exact
        # provider Decimal with 27 decimal places alongside display_precision=4), require an
        # exact Decimal match against evidence with zero rounding tolerance.
        if claim.value != expected:
            raise ReportValidationError(
                f"NumericClaim mismatch for {claim.metric!r} (exact match required when value "
                f"precision {actual_dp} exceeds display_precision={claim.display_precision}) "
                f"on {claim.evidence_id}.{claim.evidence_field}: claimed {claim.value} vs. evidence {expected}."
            )
        return

    tol = max_display_rounding_tolerance(claim.unit, dp)
    if abs(claim.value - expected) > tol:
        raise ReportValidationError(
            f"NumericClaim mismatch for {claim.metric!r} ({claim.unit}, dp={dp}, tol={tol}) "
            f"on {claim.evidence_id}.{claim.evidence_field}: claimed {claim.value} vs. evidence {expected}."
        )


@dataclass(frozen=True, slots=True)
class ExtractedStatementNumber:
    """Normalized quantitative literal extracted from factual report prose."""

    raw_text: str
    value: Decimal
    display_decimal_places: int
    abbreviation: str | None = None
    scale: Decimal = Decimal("1")
    has_currency: bool = False
    has_percent: bool = False
    has_explicit_sign: bool = False


def extract_statement_number_tokens(statement: str) -> list[ExtractedStatementNumber]:
    """Extract normalized quantitative literals from factual prose after stripping non-metric tokens."""
    cleaned = _ISO_TIMESTAMP_RE.sub(" ", statement)
    cleaned = _CLOCK_TIME_RE.sub(" ", cleaned)
    cleaned = _MONTH_DATE_RE.sub(" ", cleaned)
    cleaned = _BASE58_ADDR_RE.sub(" ", cleaned)
    cleaned = _EVIDENCE_ID_RE.sub(" ", cleaned)
    cleaned = _TIME_WINDOW_RE.sub(" ", cleaned)
    cleaned = _TOP_N_RE.sub(" ", cleaned)
    cleaned = _TIER_LABEL_RE.sub(" ", cleaned)

    extracted: list[ExtractedStatementNumber] = []
    for match in _METRIC_NUMBER_RE.finditer(cleaned):
        sign = match.group("sign1") or match.group("sign2") or match.group("sign3") or ""
        currency = match.group("curr1") or match.group("curr2")
        raw_num = match.group("number").replace(",", "")
        abbrev_raw = match.group("abbrev")
        suffix = match.group("suffix") or ""

        try:
            base_dec = Decimal(f"{sign}{raw_num}")
        except InvalidOperation:
            continue
        if not base_dec.is_finite():
            continue

        display_dp = _decimal_places(base_dec)
        abbrev = abbrev_raw.upper() if abbrev_raw else None
        scale = _ABBREVIATION_MULTIPLIERS[abbrev] if abbrev is not None else Decimal("1")
        normalized_value = base_dec * scale

        # Check trailing "USD" immediately after the matched token if no leading currency prefix
        has_currency = currency is not None
        if not has_currency:
            trailing = cleaned[match.end() : match.end() + 6]
            if re.match(r"^\s+USD\b", trailing, re.IGNORECASE):
                has_currency = True

        extracted.append(
            ExtractedStatementNumber(
                raw_text=match.group(0),
                value=normalized_value,
                display_decimal_places=display_dp,
                abbreviation=abbrev,
                scale=scale,
                has_currency=has_currency,
                has_percent=(suffix == "%"),
                has_explicit_sign=bool(sign),
            )
        )
    return extracted


def extract_statement_numbers(statement: str) -> list[Decimal]:
    """Extract numeric metric literals from factual prose after stripping dates, clock times, addresses, IDs, tier labels, and time windows."""
    return [tok.value for tok in extract_statement_number_tokens(statement)]


def _sign_compatible(tok: ExtractedStatementNumber, claim_value: Decimal) -> bool:
    """Ensure an explicit sign in prose never matches an opposite-signed claim."""
    if tok.has_explicit_sign and claim_value != Decimal("0") and tok.value != Decimal("0"):
        return (tok.value > Decimal("0")) == (claim_value > Decimal("0"))
    return True


def _statement_token_matches_claim(tok: ExtractedStatementNumber, claim: NumericClaim) -> bool:
    # Currency-marked prose literals must only match USD claims.
    if tok.has_currency and claim.unit != "usd":
        return False

    # Percentage-marked prose literals match either percent claims or explicitly
    # allowlisted bounded proportion/share ratio fields (e.g. buy_transaction_share 0.5031 <-> 50.31%).
    if tok.has_percent:
        if tok.abbreviation is not None:
            return False
        if not _sign_compatible(tok, claim.value):
            return False
        if claim.unit == "percent":
            num = tok.value
            if num == claim.value or (not tok.has_explicit_sign and abs(num) == abs(claim.value)):
                return True
            if claim.display_precision is None:
                return False
            effective_dp = max(claim.display_precision, tok.display_decimal_places)
            tol = max_display_rounding_tolerance("percent", effective_dp)
            return abs(num - claim.value) <= tol or (
                not tok.has_explicit_sign and abs(abs(num) - abs(claim.value)) <= tol
            )
        if claim.unit == "ratio" and claim.evidence_field in PERCENT_EQUIVALENT_RATIO_FIELDS:
            ratio_equiv = tok.value / Decimal("100")
            # Half-ULP tolerance at the displayed percentage precision converted to ratio space:
            # e.g., "50.31%" -> 2 dp in percent -> 4 dp in ratio -> 0.5 * 10^(-4) = 0.00005.
            ratio_dp = tok.display_decimal_places + 2
            tol = max_display_rounding_tolerance("ratio", ratio_dp)
            return abs(ratio_equiv - claim.value) <= tol or (
                not tok.has_explicit_sign and abs(abs(ratio_equiv) - abs(claim.value)) <= tol
            )
        return False

    # Abbreviated financial prose literals (K/M/B/T) are allowed for USD and token quantities
    # and validated using exact half-ULP tolerance scaled by the abbreviation multiplier.
    if tok.abbreviation is not None:
        if claim.unit not in ("usd", "tokens"):
            return False
        if not _sign_compatible(tok, claim.value):
            return False
        tol = max_display_rounding_tolerance(claim.unit, tok.display_decimal_places) * tok.scale
        return abs(tok.value - claim.value) <= tol or (
            not tok.has_explicit_sign and abs(abs(tok.value) - abs(claim.value)) <= tol
        )

    # Standard un-abbreviated numeric literal matching.
    if not _sign_compatible(tok, claim.value):
        return False
    num = tok.value
    if num == claim.value or (not tok.has_explicit_sign and abs(num) == abs(claim.value)):
        return True
    if claim.unit == "count" or claim.display_precision is None:
        return False
    # If prose displays MORE decimal places than claim.display_precision, apply the
    # strictly tighter half-ULP tolerance at tok.display_decimal_places (never looser).
    effective_dp = max(claim.display_precision, tok.display_decimal_places)
    tol = max_display_rounding_tolerance(claim.unit, effective_dp)
    return abs(num - claim.value) <= tol or (
        not tok.has_explicit_sign and abs(abs(num) - abs(claim.value)) <= tol
    )


def _validate_statement_claim_alignment(obs: ReportObservation) -> None:
    """Ensure every metric number in a factual statement matches a validated NumericClaim (and vice versa)."""
    if obs.classification != "fact":
        return

    stmt_tokens = extract_statement_number_tokens(obs.statement)
    if stmt_tokens and not obs.numeric_claims:
        raise ReportValidationError(
            f"Factual observation contains numeric values {[str(t.value) for t in stmt_tokens]} "
            f"without structured numeric_claims: {obs.statement!r}"
        )

    claim_values = [c.value for c in obs.numeric_claims]
    for tok in stmt_tokens:
        if not any(_statement_token_matches_claim(tok, claim) for claim in obs.numeric_claims):
            raise ReportValidationError(
                f"Factual statement contains numeric value {tok.raw_text} (normalized={tok.value}) "
                f"not matching any validated NumericClaim ({[str(cv) for cv in claim_values]}): {obs.statement!r}"
            )


def validate_report_against_evidence(
    report: GeneratedReportContent,
    package: EvidencePackage,
) -> list[str]:
    """Deterministically validate scope, temporal integrity, evidence IDs, units, and numeric claims.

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

    # Temporal window consistency for as_of
    if package.earliest_evidence_at is not None and package.latest_evidence_at is not None:
        if report.as_of < package.earliest_evidence_at or report.as_of > package.latest_evidence_at:
            raise ReportValidationError(
                f"Report as_of ({report.as_of.isoformat()}) is outside the evidence observation "
                f"window [{package.earliest_evidence_at.isoformat()}, {package.latest_evidence_at.isoformat()}]."
            )
        if report.as_of != package.latest_evidence_at:
            raise ReportValidationError(
                f"Report as_of ({report.as_of.isoformat()}) must match latest evidence timestamp "
                f"({package.latest_evidence_at.isoformat()})."
            )

    # Stale-evidence temporal guardrails
    if package.report_freshness == "historical_stale":
        if report.confidence != "low":
            raise ReportValidationError(
                f"Historically stale reports must have confidence='low', got {report.confidence!r}."
            )
        if not any(
            any(word in lim.lower() for word in ("stale", "historical", "sla", "outdated"))
            for lim in report.limitations
        ):
            raise ReportValidationError(
                "Historically stale report must include an explicit freshness/staleness disclosure in limitations."
            )
        texts_to_check = [report.executive_summary, report.market_conditions]
        for section in (
            report.key_observations,
            report.positive_developments,
            report.risk_factors,
            report.intelligence_events,
        ):
            texts_to_check.extend(obs.statement for obs in section)
        combined = " ".join(texts_to_check)
        for pattern in _LIVE_MARKET_PATTERNS:
            m = pattern.search(combined)
            if m is not None:
                raise ReportValidationError(
                    f"Historically stale report must not present historical observations as live "
                    f"market conditions (matched {m.group(0)!r})."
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
            _validate_statement_claim_alignment(obs)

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
