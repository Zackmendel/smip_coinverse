import asyncio
from typing import Any
import httpx
from pydantic import BaseModel, ConfigDict

from backend.config import Settings
from backend.providers.http import request_json


class OnchainResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    data: Any


class TokenInfoBundle(BaseModel):
    token_info: OnchainResponse
    pools: OnchainResponse


class PoolDetailsBundle(BaseModel):
    pool_info: OnchainResponse
    ohlcv: OnchainResponse
    trades: OnchainResponse


class OnchainProvider:
    """Async Onchain / GeckoTerminal provider.

    Uses pro-api.coingecko.com/api/v3/onchain with x-cg-pro-api-key for keyed calls,
    and sends no API key when targeting the keyless api.geckoterminal.com host.
    """

    def __init__(
        self,
        settings: Settings,
        client: httpx.AsyncClient | None = None,
        use_keyless_geckoterminal: bool = False,
    ) -> None:
        if use_keyless_geckoterminal:
            self._base_url = settings.geckoterminal_base_url.rstrip("/")
            self._headers: dict[str, str] = {"Accept": "application/json"}
        else:
            self._base_url = settings.coingecko_onchain_base_url.rstrip("/")
            self._headers = {
                "x-cg-pro-api-key": settings.coingecko_api_key.get_secret_value(),
                "Accept": "application/json",
            }
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> OnchainResponse:
        url = f"{self._base_url}/{path.lstrip('/')}"
        data = await request_json(self._client, "GET", url, headers=self._headers, params=params)
        return OnchainResponse(data=data)

    async def gt_get_networks(self) -> OnchainResponse:
        return await self._get("networks")

    async def gt_get_token_info(self, network: str = "solana", token_address: str = "") -> TokenInfoBundle:
        token_info, pools = await asyncio.gather(
            self._get(f"networks/{network}/tokens/{token_address}"),
            self._get(f"networks/{network}/tokens/{token_address}/pools"),
        )
        return TokenInfoBundle(token_info=token_info, pools=pools)

    async def gt_get_pool_details(
        self,
        network: str = "solana",
        pool_address: str = "",
        timeframe: str = "hour",
        aggregate: int = 1,
        limit: int = 100,
        currency: str = "usd",
        token: str = "base",
    ) -> PoolDetailsBundle:
        pool_info, ohlcv, trades = await asyncio.gather(
            self._get(f"networks/{network}/pools/{pool_address}"),
            self._get(
                f"networks/{network}/pools/{pool_address}/ohlcv/{timeframe}",
                params={
                    "aggregate": aggregate,
                    "limit": limit,
                    "currency": currency,
                    "token": token,
                },
            ),
            self._get(f"networks/{network}/pools/{pool_address}/trades"),
        )
        return PoolDetailsBundle(pool_info=pool_info, ohlcv=ohlcv, trades=trades)

    async def gt_get_multi_pools(self, network: str = "solana", pool_addresses: list[str] | None = None) -> OnchainResponse:
        joined = ",".join(pool_addresses or [])
        return await self._get(f"networks/{network}/pools/multi/{joined}")

    async def gt_get_token_top_holders(self, network: str = "solana", token_address: str = "") -> OnchainResponse:
        return await self._get(f"networks/{network}/tokens/{token_address}/top_holders")

    async def gt_get_token_top_traders(self, network: str = "solana", token_address: str = "") -> OnchainResponse:
        return await self._get(f"networks/{network}/tokens/{token_address}/top_traders")

    async def gt_discover_pools(
        self,
        network: str = "solana",
        endpoint_type: str = "trending_pools",
        query: str | None = None,
    ) -> OnchainResponse:
        if endpoint_type == "search":
            return await self._get("search/pools", params={"query": query or "", "network": network})
        if endpoint_type == "new_pools":
            return await self._get(f"networks/{network}/new_pools")
        if endpoint_type == "trending_pools":
            return await self._get(f"networks/{network}/trending_pools")
        return await self._get(f"networks/{network}/pools")
