from coingecko_sdk import Coingecko
from dotenv import load_dotenv
import requests
import os

load_dotenv(override=True)

# Test Coingecko API
client = Coingecko(
    pro_api_key=os.getenv("COINGECKO_API_KEY"),
    environment="pro",
)

response = client.coins.get_id("bitcoin")

print(response.model_dump_json(indent=2))

response = client.coins.markets.get(
  vs_currency="usd",
)

print(response)

coingecko_base_url = os.getenv("COINGECKO_BASE_URL")
response = requests.get(
    f"{coingecko_base_url}coins/markets?vs_currency=usd&ids=bitcoin&names=Bitcoin&symbols=btc",
    headers={
        "x-cg-pro-api-key": os.getenv("COINGECKO_API_KEY"),
    }
)

print(coingecko_base_url)

print(response.json())




# Test Solana RPC
solana_rpc_url=os.getenv("SOLANA_RPC_URL")

response = requests.post(
    solana_rpc_url,
    json={
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getHealth",
    }
)

print(response.json())

