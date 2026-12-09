from decimal import Decimal
from typing import Any
import httpx
from pydantic import BaseModel, ConfigDict, Field

from backend.config import Settings
from backend.providers.http import request_json


class CoinMarket(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    symbol: str
    name: str
    current_price: Decimal | None = None
    market_cap: Decimal | None = None
    total_volume: Decimal | None = None


class SimplePriceResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    prices: dict[str, dict[str, Decimal]] = Field(default_factory=dict)


class MarketChartResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    prices: list[list[Decimal]] = Field(default_factory=list)
    market_caps: list[list[Decimal]] = Field(default_factory=list)
    total_volumes: list[list[Decimal]] = Field(default_factory=list)


class GenericCoinGeckoResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    data: Any


class CoinGeckoProvider:
    """Async CoinGecko Pro API provider returning Pydantic models with Decimal prices."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._base_url = settings.coingecko_base_url.rstrip("/")
        self._headers = {
            "x-cg-pro-api-key": settings.coingecko_api_key.get_secret_value(),
            "Accept": "application/json",
        }
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self._base_url}/{path.lstrip('/')}"
        return await request_json(self._client, "GET", url, headers=self._headers, params=params)

    async def get_coin_markets(self, vs_currency: str = "usd", ids: str = "bitcoin") -> list[CoinMarket]:
        data = await self._get("coins/markets", params={"vs_currency": vs_currency, "ids": ids})
        return [CoinMarket.model_validate(item) for item in data]

    async def get_simple_price(
        self, ids: str = "bitcoin,solana", vs_currencies: str = "usd"
    ) -> SimplePriceResponse:
        data = await self._get("simple/price", params={"ids": ids, "vs_currencies": vs_currencies})
        return SimplePriceResponse(prices=data)

    async def get_simple_token_price(
        self,
        platform_id: str = "solana",
        contract_addresses: str = "",
        vs_currencies: str = "usd",
    ) -> SimplePriceResponse:
        data = await self._get(
            f"simple/token_price/{platform_id}",
            params={"contract_addresses": contract_addresses, "vs_currencies": vs_currencies},
        )
        return SimplePriceResponse(prices=data)

    async def get_market_chart(
        self, coin_id: str = "bitcoin", vs_currency: str = "usd", days: str = "1"
    ) -> MarketChartResponse:
        data = await self._get(
            f"coins/{coin_id}/market_chart",
            params={"vs_currency": vs_currency, "days": days},
        )
        return MarketChartResponse.model_validate(data)

    async def get_coin_ohlc(
        self, coin_id: str = "bitcoin", vs_currency: str = "usd", days: str = "1"
    ) -> GenericCoinGeckoResponse:
        data = await self._get(
            f"coins/{coin_id}/ohlc",
            params={"vs_currency": vs_currency, "days": days},
        )
        return GenericCoinGeckoResponse(data=data)

    async def search_tokens(self, query: str = "solana") -> GenericCoinGeckoResponse:
        data = await self._get("search", params={"query": query})
        return GenericCoinGeckoResponse(data=data)

    async def get_trending_search(self) -> GenericCoinGeckoResponse:
        data = await self._get("search/trending")
        return GenericCoinGeckoResponse(data=data)

    async def get_top_gainers_losers(
        self, vs_currency: str = "usd", duration: str = "24h"
    ) -> GenericCoinGeckoResponse:
        data = await self._get(
            "coins/top_gainers_losers",
            params={"vs_currency": vs_currency, "duration": duration},
        )
        return GenericCoinGeckoResponse(data=data)

    async def get_coin_categories(self) -> GenericCoinGeckoResponse:
        data = await self._get("coins/categories/list")
        return GenericCoinGeckoResponse(data=data)

    async def get_news(self, page: int = 1) -> GenericCoinGeckoResponse:
        data = await self._get("news", params={"page": page})
        return GenericCoinGeckoResponse(data=data)

    async def get_insights(self, coin_id: str = "bitcoin") -> GenericCoinGeckoResponse:
        data = await self._get(f"coins/{coin_id}/insights")
        return GenericCoinGeckoResponse(data=data)
