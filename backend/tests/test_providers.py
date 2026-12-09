from decimal import Decimal
import httpx
import pytest
from pydantic import ValidationError

from backend.config import Settings, mask_url
from backend.providers.http import parse_json_decimal, request_json
from backend.providers.onchain import OnchainProvider


def test_settings_missing_required_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COINGECKO_API_KEY", raising=False)
    monkeypatch.delenv("SOLANA_RPC_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_mask_url_strips_query_and_credentials() -> None:
    masked = mask_url("https://user:secret@rpc.example.com:8899/v1?api-key=MY_SECRET")
    assert "MY_SECRET" not in masked
    assert "secret" not in masked
    assert masked == "https://rpc.example.com:8899/v1?***"


def test_parse_json_decimal() -> None:
    parsed = parse_json_decimal('{"bitcoin": {"usd": 95123.45}}')
    assert isinstance(parsed["bitcoin"]["usd"], Decimal)
    assert parsed["bitcoin"]["usd"] == Decimal("95123.45")


@pytest.mark.asyncio
async def test_request_json_retries_on_429_and_respects_retry_after() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "rate limited"})
        return httpx.Response(200, json={"price": 123.45})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        data = await request_json(client, "GET", "https://example.com/test", max_retries=2)

    assert attempts == 2
    assert isinstance(data["price"], Decimal)
    assert data["price"] == Decimal("123.45")


@pytest.mark.asyncio
async def test_onchain_keyed_vs_keyless_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COINGECKO_API_KEY", "test-cg-key")
    monkeypatch.setenv("SOLANA_RPC_URL", "https://api.mainnet.solana.com")
    settings = Settings(_env_file=None)

    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, json={"data": []})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        keyed = OnchainProvider(settings, client=client, use_keyless_geckoterminal=False)
        await keyed.gt_get_networks()

        keyless = OnchainProvider(settings, client=client, use_keyless_geckoterminal=True)
        await keyless.gt_get_networks()

    assert seen_headers[0].get("x-cg-pro-api-key") == "test-cg-key"
    assert "x-cg-pro-api-key" not in seen_headers[1]
