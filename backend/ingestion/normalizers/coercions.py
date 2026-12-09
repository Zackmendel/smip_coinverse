"""Strict, precision-preserving coercion helpers for pure normalizers."""

from decimal import Decimal, InvalidOperation
from typing import Any
from pydantic import BaseModel

from backend.ingestion.normalizers.errors import NormalizationError


def unwrap_model(value: Any) -> Any:
    """Convert Pydantic BaseModel instances to Python dicts without float coercion."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="python")
    return value


def to_decimal(
    value: Any,
    *,
    record_ref: str,
    field: str,
    required: bool = False,
) -> Decimal | None:
    """Parse a Decimal from Decimal, str, or int.

    - Preserves None (never silently coerces missing values to 0).
    - Rejects Python float and bool to prevent binary floating-point drift.
    - Rejects NaN / Infinity.
    """
    if value is None:
        if required:
            raise NormalizationError("missing required decimal value", record_ref=record_ref, field=field)
        return None

    if isinstance(value, bool):
        raise NormalizationError("boolean is not a valid decimal", record_ref=record_ref, field=field)

    if isinstance(value, float):
        raise NormalizationError(
            f"raw float {value!r} is disallowed; parse JSON with Decimal",
            record_ref=record_ref,
            field=field,
        )

    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            if required:
                raise NormalizationError("empty string for required decimal", record_ref=record_ref, field=field)
            return None
        try:
            dec = Decimal(stripped)
        except InvalidOperation as exc:
            raise NormalizationError(f"invalid decimal string {value!r}", record_ref=record_ref, field=field) from exc
    else:
        raise NormalizationError(
            f"unsupported decimal type {type(value).__name__}",
            record_ref=record_ref,
            field=field,
        )

    if not dec.is_finite():
        raise NormalizationError(f"non-finite decimal {dec!r}", record_ref=record_ref, field=field)
    return dec


def to_int(
    value: Any,
    *,
    record_ref: str,
    field: str,
    required: bool = False,
) -> int | None:
    """Parse an integer while rejecting booleans and floats."""
    if value is None:
        if required:
            raise NormalizationError("missing required integer value", record_ref=record_ref, field=field)
        return None
    if isinstance(value, bool) or isinstance(value, float):
        raise NormalizationError(
            f"invalid integer type {type(value).__name__}",
            record_ref=record_ref,
            field=field,
        )
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            if required:
                raise NormalizationError("empty string for required integer", record_ref=record_ref, field=field)
            return None
        try:
            return int(stripped)
        except ValueError as exc:
            raise NormalizationError(f"invalid integer string {value!r}", record_ref=record_ref, field=field) from exc
    raise NormalizationError(
        f"unsupported integer type {type(value).__name__}",
        record_ref=record_ref,
        field=field,
    )


def require_non_empty_str(value: Any, *, record_ref: str, field: str) -> str:
    """Require a non-empty string value."""
    if not isinstance(value, str) or not value.strip():
        raise NormalizationError("expected non-empty string", record_ref=record_ref, field=field)
    return value.strip()


def optional_str(value: Any, *, record_ref: str, field: str) -> str | None:
    """Return a stripped string or None."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise NormalizationError(
            f"expected string or None, got {type(value).__name__}",
            record_ref=record_ref,
            field=field,
        )
    stripped = value.strip()
    return stripped or None


def strip_network_prefix(
    value: Any,
    *,
    network: str = "solana",
    record_ref: str,
    field: str,
) -> str:
    """Strip GeckoTerminal '<network>_' prefix (e.g. 'solana_<mint>') if present."""
    raw = require_non_empty_str(value, record_ref=record_ref, field=field)
    prefix = f"{network}_"
    if raw.startswith(prefix):
        stripped = raw[len(prefix):]
        if not stripped:
            raise NormalizationError("empty address after network prefix", record_ref=record_ref, field=field)
        return stripped
    return raw
