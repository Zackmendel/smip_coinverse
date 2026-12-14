"""Reusable test-only Solana administrator wallet authentication helpers.

Exercises the real challenge -> Ed25519 signature -> verify -> HttpOnly cookie + CSRF flow
using ephemeral test-only keypairs and secrets. Never touches production .env or real wallets.
"""

from typing import Any
import uuid
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import httpx
from pydantic import SecretStr

from backend.auth.solana import encode_base58
from backend.config import DatabaseSettings

TEST_ORIGIN = "http://127.0.0.1:3000"
TEST_AUTH_SECRET = "smip-ephemeral-test-session-secret-minimum-32-chars-0123456789"


def generate_test_solana_keypair() -> tuple[Ed25519PrivateKey, str]:
    priv = Ed25519PrivateKey.generate()
    pub_bytes = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return priv, encode_base58(pub_bytes)


def sign_message_b58(priv: Ed25519PrivateKey, message: str) -> str:
    return encode_base58(priv.sign(message.encode("utf-8")))


def build_test_admin_settings(
    *,
    database_url: SecretStr | None = None,
    **extra: Any,
) -> tuple[DatabaseSettings, Ed25519PrivateKey, str]:
    priv, wallet = generate_test_solana_keypair()
    session_secret = extra.pop(
        "smip_auth_session_secret",
        SecretStr(f"smip-ephemeral-test-secret-{uuid.uuid4().hex}-0123456789"),
    )
    settings = DatabaseSettings(
        _env_file=None,
        database_url=database_url,
        cors_origins=[TEST_ORIGIN, "http://localhost:3000"],
        smip_admin_wallet_address=wallet,
        smip_auth_session_secret=session_secret,
        smip_auth_session_ttl_hours=12,
        smip_auth_challenge_ttl_minutes=5,
        **extra,
    )
    return settings, priv, wallet


async def authenticate_admin_client(
    client: httpx.AsyncClient,
    *,
    priv_key: Ed25519PrivateKey,
    wallet_address: str,
    origin: str = TEST_ORIGIN,
) -> str:
    """Authenticate an httpx.AsyncClient via the real Solana challenge/verify endpoints.

    Attaches the resulting HttpOnly session cookie (handled by httpx cookie jar) and sets
    default `Origin` and `X-CSRF-Token` headers on `client` for subsequent admin requests.
    """
    ch_resp = await client.post(
        "/api/v1/auth/challenge",
        json={"wallet_address": wallet_address},
        headers={"Origin": origin},
    )
    assert ch_resp.status_code == 200, ch_resp.text
    ch = ch_resp.json()

    sig = sign_message_b58(priv_key, ch["message"])
    v_resp = await client.post(
        "/api/v1/auth/verify",
        json={
            "challenge_id": ch["challenge_id"],
            "wallet_address": wallet_address,
            "signature": sig,
        },
        headers={"Origin": origin},
    )
    assert v_resp.status_code == 200, v_resp.text
    body = v_resp.json()
    assert body["authenticated"] is True
    csrf_token: str = body["csrf_token"]
    client.headers["Origin"] = origin
    client.headers["X-CSRF-Token"] = csrf_token
    return csrf_token
