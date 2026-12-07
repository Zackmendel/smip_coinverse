import os
import requests
from dotenv import load_dotenv
from coingecko_sdk import Coingecko

# Load environment variables
load_dotenv(override=True)

class CryptoDataHub:
    def __init__(self):
        # Initialize official CoinGecko Pro SDK client
        self.cg_client = Coingecko(
            pro_api_key=os.getenv("COINGECKO_API_KEY"),
            environment="pro",
            base_url=None
        )
        
        # Base configurations for external sources
        self.cg_base_url = os.getenv("COINGECKO_BASE_URL", "https://pro-api.coingecko.com/api/v3/")
        self.geckoterminal_base_url = "https://api.geckoterminal.com/api/v2"
        self.solana_rpc_url = os.getenv("SOLANA_RPC_URL")
        
        self.cg_headers = {
            "x-cg-pro-api-key": os.getenv("COINGECKO_API_KEY"),
            "Accept": "application/json"
        }

    # ==========================================
    # 1. COINGECKO API ENDPOINTS (Using SDK & REST)
    # ==========================================
    def get_coin_markets(self, vs_currency="usd", ids="bitcoin"):
        """Market rankings and statistics via SDK"""
        return self.cg_client.coins.markets.get(vs_currency=vs_currency, ids=ids)

    def get_simple_price(self, ids="bitcoin,solana", vs_currencies="usd"):
        """Current prices lookup"""
        return self.cg_client.simple.price.get(ids=ids, vs_currencies=vs_currencies)

    def get_market_chart(self, coin_id="bitcoin", vs_currency="usd", days="1"):
        """Historical market data"""
        return self.cg_client.coins.market_chart.get(id=coin_id, vs_currency=vs_currency, days=days)

    def get_coin_ohlc(self, coin_id="bitcoin", vs_currency="usd", days="1"):
        """Aggregated candlestick data"""
        return self.cg_client.coins.ohlc.get(id=coin_id, vs_currency=vs_currency, days=days)

    def search_tokens(self, query="solana"):
        """Coin and token discovery search"""
        return self.cg_client.search.get(query=query)

    def get_trending_search(self):
        """Trending assets search"""
        return self.cg_client.search.trending.get()

    def get_top_gainers_losers(self, vs_currency="usd", duration="24h"):
        """Market movers"""
        return self.cg_client.coins.top_gainers_losers.get(vs_currency=vs_currency, duration=duration)

    def get_coin_categories(self):
        """Sector and category information"""
        return self.cg_client.coins.categories.list()

    # ==========================================
    # 2. GECKOTERMINAL API ENDPOINTS (Using Requests)
    # ==========================================
    def gt_get_networks(self):
        """Identify supported networks"""
        url = f"{self.geckoterminal_base_url}/networks"
        return requests.get(url, headers=self.cg_headers).json()

    def gt_get_token_info(self, network="solana", token_address=""):
        """Token information and pool linkages"""
        url = f"{self.geckoterminal_base_url}/networks/{network}/tokens/{token_address}"
        pools_url = f"{self.geckoterminal_base_url}/networks/{network}/tokens/{token_address}/pools"
        return {
            "token_info": requests.get(url, headers=self.cg_headers).json(),
            "pools": requests.get(pools_url, headers=self.cg_headers).json()
        }

    def gt_get_pool_details(self, network="solana", pool_address=""):
        """Individual pool information, trades & historical OHLCV"""
        base = f"{self.geckoterminal_base_url}/networks/{network}/pools/{pool_address}"
        return {
            "pool_info": requests.get(base, headers=self.cg_headers).json(),
            "ohlcv": requests.get(f"{base}/ohlcv/hour", headers=self.cg_headers).json(),
            "trades": requests.get(f"{base}/trades", headers=self.cg_headers).json()
        }

    def gt_discover_pools(self, network="solana", endpoint_type="trending_pools"):
        """Discover top, new, or trending pools / search pools"""
        if endpoint_type == "search":
            url = f"{self.geckoterminal_base_url}/search/pools"
        else:
            url = f"{self.geckoterminal_base_url}/networks/{network}/{endpoint_type}"
        return requests.get(url, headers=self.cg_headers).json()

    # ==========================================
    # 3. SOLANA RPC ENDPOINTS (JSON-RPC via Requests)
    # ==========================================
    def _solana_rpc_call(self, method, params=None):
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": params or []
        }
        response = requests.post(self.solana_rpc_url, json=payload)
        return response.json()

    def sol_get_account_info(self, pubkey):
        """Retrieve account information"""
        return self._solana_rpc_call("getAccountInfo", [pubkey, {"encoding": "jsonParsed"}])

    def sol_get_token_supply(self, mint_pubkey):
        """Retrieve mint supply"""
        return self._solana_rpc_call("getTokenSupply", [mint_pubkey])

    def sol_get_token_largest_accounts(self, mint_pubkey):
        """Retrieve largest token accounts"""
        return self._solana_rpc_call("getTokenLargestAccounts", [mint_pubkey])

    def sol_get_token_accounts_by_owner(self, owner_pubkey, mint_pubkey):
        """Retrieve token accounts for an owner by mint or program ID"""
        return self._solana_rpc_call("getTokenAccountsByOwner", [
            owner_pubkey, 
            {"mint": mint_pubkey}, 
            {"encoding": "jsonParsed"}
        ])

    def sol_get_signatures_for_address(self, pubkey, limit=10):
        """Retrieve transaction signatures for address"""
        return self._solana_rpc_call("getSignaturesForAddress", [pubkey, {"limit": limit}])

    def sol_get_transaction(self, signature):
        """Retrieve full transaction details"""
        return self._solana_rpc_call("getTransaction", [signature, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}])

    def sol_get_multiple_accounts(self, pubkeys_list):
        """Retrieve multiple accounts efficiently"""
        return self._solana_rpc_call("getMultipleAccounts", [pubkeys_list, {"encoding": "jsonParsed"}])


# Example Usage Verification Block
if __name__ == "__main__":
    hub = CryptoDataHub()
    
    # Test CoinGecko SDK Integration
    print("--- Testing CoinGecko ---")
    print(hub.get_simple_price(ids="bitcoin,solana", vs_currencies="usd"))
    
    # Test GeckoTerminal Integration
    print("--- Testing GeckoTerminal ---")
    print(hub.gt_get_networks())
    
    # Test Solana RPC Integration
    print("--- Testing Solana RPC ---")
    print(hub.solana_rpc_url and hub._solana_rpc_call("getHealth"))