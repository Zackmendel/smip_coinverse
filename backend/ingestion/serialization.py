"""Precision-preserving JSONB serialization utilities.

Note on representation:
Converting parsed provider payloads containing Python `Decimal` objects into
PostgreSQL JSONB produces a precision-preserving parsed JSONB representation
(Decimal -> exact decimal string, aware datetime -> UTC ISO-8601 string).
It is NOT a byte-for-byte copy of the original HTTP response body.
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
import uuid
from pydantic import BaseModel


def to_jsonb_safe(value: Any, *, _path: str = "$") -> Any:
    """Recursively convert values into JSONB-serializable primitives without float drift.

    - Decimal -> exact string via format(value, 'f') / str(value) without float conversion.
    - datetime -> UTC ISO-8601 string (rejects naive datetimes).
    - UUID -> string.
    - BaseModel -> dumped as Python objects then recursively converted.
    - float -> rejected to prevent accidental binary floating-point leakage in financial payloads.
    """
    if value is None or isinstance(value, (str, bool, int)):
        return value

    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Non-finite Decimal at {_path}: {value!r}")
        return str(value)

    if isinstance(value, float):
        raise TypeError(
            f"Raw float encountered at {_path}: {value!r}. "
            "Use Decimal for financial values to avoid binary floating-point precision loss."
        )

    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"Naive datetime encountered at {_path}; UTC-aware datetime required.")
        return value.astimezone(timezone.utc).isoformat()

    if isinstance(value, uuid.UUID):
        return str(value)

    if isinstance(value, BaseModel):
        return to_jsonb_safe(value.model_dump(mode="python"), _path=_path)

    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            result[key_str] = to_jsonb_safe(item, _path=f"{_path}.{key_str}")
        return result

    if isinstance(value, (list, tuple)):
        return [
            to_jsonb_safe(item, _path=f"{_path}[{idx}]")
            for idx, item in enumerate(value)
        ]

    raise TypeError(f"Unsupported type for JSONB serialization at {_path}: {type(value).__name__}")
