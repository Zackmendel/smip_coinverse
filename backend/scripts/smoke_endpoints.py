import asyncio
import json
from pathlib import Path
from typing import Any, Awaitable, Callable
import httpx
from pydantic import BaseModel

from backend.config import get_settings
from backend.providers.coingecko import CoinGeckoProvider
from backend.providers.onchain import OnchainProvider
from backend.providers.solana_rpc import SolanaRPCProvider

FIXTURES_DIR = Path("data/fixtures")
DOCS_PATH = Path("docs/endpoints.md")

SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_SOL_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_USDC_POOL = "58oQChx4yWmvKdwLLZzBi4ChoCc2fqCUWBkwMihLYQo2"


def _record_fixture(name: str, payload: Any) -> None:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, list):
        data = [item.model_dump(mode="json") if isinstance(item, BaseModel) else item for item in payload]
    elif isinstance(payload, BaseModel):
        data = payload.model_dump(mode="json")
    else:
        data = payload
    (FIXTURES_DIR / f"{name}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


async def _probe(
    name: str,
    endpoint: str,
    coro_fn: Callable[[], Awaitable[Any]],
) -> dict[str, str]:
    try:
        result = await coro_fn()
        _record_fixture(name, result)
        return {"name": name, "endpoint": endpoint, "status": "works", "credits": "1"}
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        status = "403" if code == 403 else f"HTTP {code}"
        if code in (402, 403):
            body = exc.response.text.lower()
            if "plan" in body or "upgrade" in body or "tier" in body:
                status = "needs-higher-plan"
        _record_fixture(name, {"error": status, "status_code": code, "detail": exc.response.text[:300]})
        return {"name": name, "endpoint": endpoint, "status": status, "credits": "0"}
    except Exception as exc:
        _record_fixture(name, {"error": type(exc).__name__, "detail": str(exc)})
        return {"name": name, "endpoint": endpoint, "status": f"error ({type(exc).__name__})", "credits": "0"}


def _write_docs(results: list[dict[str, str]]) -> None:
    DOCS_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Endpoint Smoke Results",
        "",
        "| Name | Endpoint | Status | Credits Used |",
        "| --- | --- | --- | --- |",
    ]
    for row in results:
        lines.append(f"| {row['name']} | `{row['endpoint']}` | {row['status']} | {row['credits']} |")
    lines.append("")
    DOCS_PATH.write_text("\n".join(lines), encoding="utf-8")


async def main() -> None:
    settings = get_settings()
    cg = CoinGeckoProvider(settings)
    onchain = OnchainProvider(settings)
    solana = SolanaRPCProvider(settings)

    try:
        probes = [
            _probe("coingecko_simple_price", "GET /simple/price", lambda: cg.get_simple_price(ids="bitcoin,solana", vs_currencies="usd")),
            _probe("coingecko_simple_token_price_solana", "GET /simple/token_price/solana", lambda: cg.get_simple_token_price(platform_id="solana", contract_addresses=USDC_SOL_MINT, vs_currencies="usd")),
            _probe("coingecko_news", "GET /news", lambda: cg.get_news()),
            _probe("coingecko_insights", "GET /coins/bitcoin/insights", lambda: cg.get_insights(coin_id="bitcoin")),
            _probe("onchain_networks", "GET /onchain/networks", lambda: onchain.gt_get_networks()),
            _probe("onchain_multi_pools", "GET /onchain/networks/solana/pools/multi/{addresses}", lambda: onchain.gt_get_multi_pools(network="solana", pool_addresses=[SOL_USDC_POOL])),
            _probe("onchain_top_holders", "GET /onchain/networks/solana/tokens/{address}/top_holders", lambda: onchain.gt_get_token_top_holders(network="solana", token_address=SOL_MINT)),
            _probe("onchain_top_traders", "GET /onchain/networks/solana/tokens/{address}/top_traders", lambda: onchain.gt_get_token_top_traders(network="solana", token_address=SOL_MINT)),
            _probe("onchain_pool_details_and_trades", "GET /onchain/networks/solana/pools/{address} (+ohlcv, +trades)", lambda: onchain.gt_get_pool_details(network="solana", pool_address=SOL_USDC_POOL)),
            _probe("solana_get_health", "POST getHealth", lambda: solana.get_health()),
            _probe("solana_get_token_supply", "POST getTokenSupply", lambda: solana.sol_get_token_supply(USDC_SOL_MINT)),
        ]
        results = await asyncio.gather(*probes)
        _write_docs(results)
        for r in results:
            print(f"{r['name']}: {r['status']}")
    finally:
        await asyncio.gather(cg.aclose(), onchain.aclose(), solana.aclose())


if __name__ == "__main__":
    asyncio.run(main())
