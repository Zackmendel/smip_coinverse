"""UTC timestamp validation and minute-floor observation identity helpers.

Timestamp Policy:
- Provider observation time, fetch time, and database ingestion time are
  conceptually distinct.
- Whenever a provider supplies an observation timestamp, preserve that exact
  timestamp normalized to UTC.
- For endpoints without a provider observation timestamp, derive `observed_at`
  via `floor_utc_minute(fetch_started_at)` using a single `fetch_started_at`
  captured once per provider request/batch and reused across all normalized
  records derived from that response.
- Minute-floor timestamps represent minute-level observation identity:
  distinct observations within the same UTC minute may collide on the same
  idempotency key, and retries crossing a minute boundary may produce another
  observation. This is an accepted MVP trade-off.
"""

from datetime import datetime, timezone


def require_utc_datetime(value: datetime, *, field_name: str = "timestamp") -> datetime:
    """Validate that a datetime is timezone-aware and normalize it to UTC."""
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a datetime, got {type(value).__name__}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware (naive datetimes are rejected)")
    return value.astimezone(timezone.utc)


def parse_utc_timestamp(
    value: str | int | datetime,
    *,
    field_name: str = "timestamp",
) -> datetime:
    """Parse an ISO-8601 string, Unix epoch seconds int, or aware datetime into UTC.

    Rejects naive ISO-8601 strings (missing timezone offset or 'Z') and rejects
    booleans/floats to avoid silent assumptions.
    """
    if isinstance(value, bool):
        raise ValueError(f"{field_name} cannot be a boolean")

    if isinstance(value, datetime):
        return require_utc_datetime(value, field_name=field_name)

    if isinstance(value, int):
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OverflowError, OSError, ValueError) as exc:
            raise ValueError(f"Invalid Unix timestamp for {field_name}: {value!r}") from exc

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError(f"{field_name} cannot be an empty string")
        normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError(f"Invalid ISO-8601 timestamp for {field_name}: {value!r}") from exc
        return require_utc_datetime(parsed, field_name=field_name)

    raise ValueError(f"Unsupported timestamp type for {field_name}: {type(value).__name__}")


def floor_utc_minute(fetch_started_at: datetime) -> datetime:
    """Return the UTC minute floor (second=0, microsecond=0) of a single fetch_started_at."""
    utc_dt = require_utc_datetime(fetch_started_at, field_name="fetch_started_at")
    return utc_dt.replace(second=0, microsecond=0)
