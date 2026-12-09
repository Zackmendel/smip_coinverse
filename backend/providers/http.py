import asyncio
import json
from decimal import Decimal
from typing import Any
import httpx

from backend.config import mask_url

RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def parse_json_decimal(text: str) -> Any:
    """Parse JSON text with all floating-point numbers converted to Decimal."""
    return json.loads(text, parse_float=Decimal)


def _retry_delay(response: httpx.Response, attempt: int, base_delay: float = 0.5) -> float:
    """Compute retry delay, respecting Retry-After header when present."""
    retry_after = response.headers.get("Retry-After")
    if retry_after is not None:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass
    return base_delay * (2**attempt)


async def request_json(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: Any | None = None,
    max_retries: int = 3,
    mask_endpoint: bool = False,
) -> Any:
    """Execute an async HTTP request with retries, backoff, status checks, and Decimal JSON parsing."""
    display_url = mask_url(url) if mask_endpoint else url

    for attempt in range(max_retries + 1):
        try:
            response = await client.request(
                method,
                url,
                headers=headers,
                params=params,
                json=json_body,
            )
        except httpx.RequestError as exc:
            if attempt >= max_retries:
                raise RuntimeError(f"HTTP request failed for {display_url}: {type(exc).__name__}") from exc
            await asyncio.sleep(0.5 * (2**attempt))
            continue

        if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
            await asyncio.sleep(_retry_delay(response, attempt))
            continue

        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise httpx.HTTPStatusError(
                f"HTTP {response.status_code} for {display_url}",
                request=exc.request,
                response=exc.response,
            ) from exc

        return parse_json_decimal(response.text)

    raise RuntimeError(f"Exhausted retries for {display_url}")
