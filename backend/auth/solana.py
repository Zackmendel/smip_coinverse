"""Cryptographic Base58 validation, Ed25519 signature verification, and SIWS message builder."""

from datetime import datetime
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from backend.ingestion.timestamps import require_utc_datetime

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {ch: idx for idx, ch in enumerate(_B58_ALPHABET)}


def decode_base58(raw: str) -> bytes:
    """Strictly decode a Base58 string (Bitcoin/Solana alphabet) to bytes."""
    if not isinstance(raw, str) or not raw:
        raise ValueError("Base58 value must be a non-empty string.")
    num = 0
    for ch in raw:
        val = _B58_INDEX.get(ch)
        if val is None:
            raise ValueError(f"Invalid Base58 character: {ch!r}")
        num = num * 58 + val

    leading_zeros = 0
    for ch in raw:
        if ch == "1":
            leading_zeros += 1
        else:
            break

    decoded = num.to_bytes((num.bit_length() + 7) // 8, "big") if num > 0 else b""
    return (b"\x00" * leading_zeros) + decoded


def encode_base58(data: bytes) -> str:
    """Encode bytes into canonical Base58 string."""
    if not data:
        return ""
    num = int.from_bytes(data, "big")
    chars: list[str] = []
    while num > 0:
        num, rem = divmod(num, 58)
        chars.append(_B58_ALPHABET[rem])
    for byte in data:
        if byte == 0:
            chars.append("1")
        else:
            break
    return "".join(reversed(chars))


def validate_solana_public_key(wallet_address: str) -> bytes:
    """Validate a Solana Base58 public key and return its exact 32-byte Ed25519 public key."""
    clean = wallet_address.strip() if isinstance(wallet_address, str) else ""
    if len(clean) < 32 or len(clean) > 48:
        raise ValueError("Invalid Solana wallet address length.")
    raw_bytes = decode_base58(clean)
    if len(raw_bytes) != 32:
        raise ValueError("Solana wallet public key must decode to exactly 32 bytes.")
    # Validate key bytes are accepted by Ed25519PublicKey
    Ed25519PublicKey.from_public_bytes(raw_bytes)
    return raw_bytes


def verify_solana_signature(
    *,
    wallet_address: str,
    message: str,
    signature_b58: str,
) -> bool:
    """Verify an Ed25519 signature over UTF-8 `message` against `wallet_address`."""
    try:
        pubkey_bytes = validate_solana_public_key(wallet_address)
        sig_bytes = decode_base58(signature_b58.strip())
    except ValueError:
        return False

    if len(sig_bytes) != 64:
        return False

    try:
        pubkey = Ed25519PublicKey.from_public_bytes(pubkey_bytes)
        pubkey.verify(sig_bytes, message.encode("utf-8"))
        return True
    except (InvalidSignature, ValueError):
        return False


def build_siws_challenge_message(
    *,
    domain: str,
    origin: str,
    wallet_address: str,
    nonce: str,
    issued_at: datetime,
    expires_at: datetime,
) -> str:
    """Build a canonical Sign-In With Solana (SIWS) administrator authentication message."""
    issued_utc = require_utc_datetime(issued_at, field_name="issued_at")
    expires_utc = require_utc_datetime(expires_at, field_name="expires_at")
    return (
        f"{domain} wants you to sign in with your Solana account:\n"
        f"{wallet_address}\n\n"
        f"Sign in as SMIP Administrator. This signature-only request will not trigger a "
        f"blockchain transaction or cost any gas fees.\n\n"
        f"URI: {origin}\n"
        f"Version: 1\n"
        f"Chain ID: mainnet\n"
        f"Nonce: {nonce}\n"
        f"Issued At: {issued_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
        f"Expiration Time: {expires_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}"
    )
