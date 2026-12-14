from typing import Any
import httpx
from pydantic import BaseModel, ConfigDict

from backend.config import Settings
from backend.providers.http import request_json


class SolanaRPCResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    jsonrpc: str = "2.0"
    id: int = 1
    result: Any = None
    error: dict[str, Any] | None = None


class SolanaRPCProvider:
    """Async Solana JSON-RPC provider. Never logs or exposes the RPC URL."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self._rpc_url = settings.solana_rpc_url.get_secret_value()
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _call(self, method: str, params: list[Any] | None = None) -> SolanaRPCResponse:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params or [],
        }
        data = await request_json(
            self._client,
            "POST",
            self._rpc_url,
            json_body=payload,
            mask_endpoint=True,
        )
        return SolanaRPCResponse.model_validate(data)

    async def get_health(self) -> SolanaRPCResponse:
        return await self._call("getHealth")

    async def sol_get_account_info(self, pubkey: str) -> SolanaRPCResponse:
        return await self._call("getAccountInfo", [pubkey, {"encoding": "jsonParsed"}])

    async def sol_get_token_supply(self, mint_pubkey: str) -> SolanaRPCResponse:
        return await self._call("getTokenSupply", [mint_pubkey])

    async def sol_get_token_largest_accounts(self, mint_pubkey: str) -> SolanaRPCResponse:
        return await self._call("getTokenLargestAccounts", [mint_pubkey])

    async def sol_get_token_accounts_by_owner(self, owner_pubkey: str, mint_pubkey: str) -> SolanaRPCResponse:
        return await self._call(
            "getTokenAccountsByOwner",
            [owner_pubkey, {"mint": mint_pubkey}, {"encoding": "jsonParsed"}],
        )

    async def sol_get_signatures_for_address(self, pubkey: str, limit: int = 10) -> SolanaRPCResponse:
        return await self._call("getSignaturesForAddress", [pubkey, {"limit": limit}])

    async def sol_get_transaction(self, signature: str) -> SolanaRPCResponse:
        return await self._call(
            "getTransaction",
            [signature, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}],
        )

    async def sol_get_multiple_accounts(self, pubkeys_list: list[str]) -> SolanaRPCResponse:
        return await self._call("getMultipleAccounts", [pubkeys_list, {"encoding": "jsonParsed"}])

    async def sol_get_recent_performance_samples(self, limit: int = 5) -> SolanaRPCResponse:
        bounded_limit = max(1, min(limit, 720))
        return await self._call("getRecentPerformanceSamples", [bounded_limit])

    async def sol_get_epoch_info(self) -> SolanaRPCResponse:
        return await self._call("getEpochInfo")
