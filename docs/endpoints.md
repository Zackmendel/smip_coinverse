# Endpoint Smoke Results

| Name | Endpoint | Status | Credits Used |
| --- | --- | --- | --- |
| coingecko_simple_price | `GET /simple/price` | works | 1 |
| coingecko_simple_token_price_solana | `GET /simple/token_price/solana` | works | 1 |
| coingecko_news | `GET /news` | works | 1 |
| coingecko_insights | `GET /coins/bitcoin/insights` | HTTP 401 | 0 |
| onchain_networks | `GET /onchain/networks` | works | 1 |
| onchain_multi_pools | `GET /onchain/networks/solana/pools/multi/{addresses}` | works | 1 |
| onchain_top_holders | `GET /onchain/networks/solana/tokens/{address}/top_holders` | works | 1 |
| onchain_top_traders | `GET /onchain/networks/solana/tokens/{address}/top_traders` | HTTP 404 | 0 |
| onchain_pool_details_and_trades | `GET /onchain/networks/solana/pools/{address} (+ohlcv, +trades)` | works | 1 |
| solana_get_health | `POST getHealth` | works | 1 |
| solana_get_token_supply | `POST getTokenSupply` | works | 1 |
