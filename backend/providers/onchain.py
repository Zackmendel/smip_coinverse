import asyncio
from dataclasses import dataclass
from typing import Any
import httpx
from pydantic import BaseModel, ConfigDict

from backend.config import Settings
from backend.providers.http import request_json

# Documented CoinGecko Onchain / GeckoTerminal request limits:
# - Discovery endpoints return up to 20 pools per page; standard pagination is bounded to <= 10 pages.
# - Multi-pool batch endpoint accepts up to 30 pool addresses per request.
MAX_DISCOVERY_PAGES: int = 10
DEFAULT_DISCOVERY_PAGE_SIZE: int = 20
MAX_MULTI_POOL_ADDRESSES: int = 30
SUPPORTED_DISCOVERY_ENDPOINTS: frozenset[str] = frozenset(
    {"trending_pools", "new_pools", "pools", "search"}
)


@dataclass(frozen=True, slots=True)
class DiscoveryPageResult:
    """Single fetched discovery page with request provenance for raw_api_responses."""

    page: int
    endpoint: str
    request_params: dict[str, Any]
    response: "OnchainResponse"
    items_returned: int


@dataclass(frozen=True, slots=True)
class DiscoveryResourceEntry:
    """Deduplicated pool resource retaining the page number that first returned it."""

    pool_address: str
    page: int
    resource: dict[str, Any]


@dataclass(frozen=True, slots=True)
class PaginatedPoolDiscoveryResult:
    """Bounded, deduplicated result of a paginated GeckoTerminal pool discovery sweep."""

    network: str
    endpoint_type: str
    pages: tuple[DiscoveryPageResult, ...]
    entries: tuple[DiscoveryResourceEntry, ...]
    duplicates_skipped: int
    truncated_by_max_results: bool
    truncated_by_max_pages: bool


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
        addrs = list(pool_addresses or [])
        if len(addrs) > MAX_MULTI_POOL_ADDRESSES:
            raise ValueError(
                f"gt_get_multi_pools accepts at most {MAX_MULTI_POOL_ADDRESSES} pool addresses "
                f"per request (got {len(addrs)})."
            )
        joined = ",".join(addrs)
        return await self._get(f"networks/{network}/pools/multi/{joined}")

    async def gt_get_token_top_holders(self, network: str = "solana", token_address: str = "") -> OnchainResponse:
        return await self._get(f"networks/{network}/tokens/{token_address}/top_holders")

    async def gt_get_token_top_traders(self, network: str = "solana", token_address: str = "") -> OnchainResponse:
        return await self._get(f"networks/{network}/tokens/{token_address}/top_traders")

    def _discovery_path_and_params(
        self,
        *,
        network: str,
        endpoint_type: str,
        page: int,
        query: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        if page < 1 or page > MAX_DISCOVERY_PAGES:
            raise ValueError(f"page must be between 1 and {MAX_DISCOVERY_PAGES} (got {page}).")
        if endpoint_type == "search":
            return "search/pools", {"query": query or "", "network": network, "page": page}
        if endpoint_type == "new_pools":
            return f"networks/{network}/new_pools", {"page": page}
        if endpoint_type == "trending_pools":
            return f"networks/{network}/trending_pools", {"page": page}
        if endpoint_type == "pools":
            return f"networks/{network}/pools", {"page": page}
        raise ValueError(
            f"Unsupported discovery endpoint_type {endpoint_type!r}; "
            f"expected one of {sorted(SUPPORTED_DISCOVERY_ENDPOINTS)}."
        )

    async def gt_discover_pools(
        self,
        network: str = "solana",
        endpoint_type: str = "trending_pools",
        query: str | None = None,
        page: int = 1,
    ) -> OnchainResponse:
        path, params = self._discovery_path_and_params(
            network=network,
            endpoint_type=endpoint_type,
            page=page,
            query=query,
        )
        return await self._get(path, params=params)

    async def gt_discover_pools_paginated(
        self,
        *,
        network: str = "solana",
        endpoint_type: str = "trending_pools",
        query: str | None = None,
        max_pages: int = 2,
        max_results: int = 100,
        pacer: Any = None,
    ) -> PaginatedPoolDiscoveryResult:
        """Fetch bounded discovery pages, deduplicating pools across pages by address.

        Stops early when a page returns no resources, fewer items than a full page
        (when the provider reports a short final page), or when `max_results` /
        `max_pages` is reached. Never performs unbounded scans.
        """
        if max_pages < 1 or max_pages > MAX_DISCOVERY_PAGES:
            raise ValueError(
                f"max_pages must be between 1 and {MAX_DISCOVERY_PAGES} (got {max_pages})."
            )
        if max_results < 1:
            raise ValueError(f"max_results must be >= 1 (got {max_results}).")

        pages: list[DiscoveryPageResult] = []
        entries: list[DiscoveryResourceEntry] = []
        seen_addresses: set[str] = set()
        duplicates_skipped = 0
        truncated_by_max_results = False
        truncated_by_max_pages = False

        for page_num in range(1, max_pages + 1):
            path, params = self._discovery_path_and_params(
                network=network,
                endpoint_type=endpoint_type,
                page=page_num,
                query=query,
            )
            if pacer is not None:
                async with pacer.slot():
                    response = await self._get(path, params=params)
            else:
                response = await self._get(path, params=params)

            raw_items = response.data.get("data") if isinstance(response.data, dict) else response.data
            items = raw_items if isinstance(raw_items, list) else []

            pages.append(
                DiscoveryPageResult(
                    page=page_num,
                    endpoint=f"GET /onchain/{path}",
                    request_params=params,
                    response=response,
                    items_returned=len(items),
                )
            )

            if not items:
                break

            for res in items:
                if not isinstance(res, dict):
                    continue
                attrs = res.get("attributes")
                addr = attrs.get("address") if isinstance(attrs, dict) else None
                if not isinstance(addr, str) or not addr.strip():
                    continue
                clean_addr = addr.strip()
                if clean_addr in seen_addresses:
                    duplicates_skipped += 1
                    continue
                if len(entries) >= max_results:
                    truncated_by_max_results = True
                    break
                seen_addresses.add(clean_addr)
                entries.append(
                    DiscoveryResourceEntry(
                        pool_address=clean_addr,
                        page=page_num,
                        resource=res,
                    )
                )

            if truncated_by_max_results:
                break

            if len(items) < DEFAULT_DISCOVERY_PAGE_SIZE:
                break

            if page_num == max_pages:
                truncated_by_max_pages = True

        return PaginatedPoolDiscoveryResult(
            network=network,
            endpoint_type=endpoint_type,
            pages=tuple(pages),
            entries=tuple(entries),
            duplicates_skipped=duplicates_skipped,
            truncated_by_max_results=truncated_by_max_results,
            truncated_by_max_pages=truncated_by_max_pages,
        )
