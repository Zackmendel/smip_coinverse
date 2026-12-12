"""Single-administrator Solana wallet authentication package (V2.4)."""

from backend.auth.service import (
    ADMIN_COOKIE_NAME_HTTP,
    ADMIN_COOKIE_NAME_HTTPS,
    AdminSessionContext,
    AuthConfigurationError,
    AuthError,
    AuthForbiddenError,
    AuthUnauthorizedError,
    clear_session_cookie,
    create_auth_challenge,
    get_active_admin_session,
    is_https_request,
    revoke_admin_session,
    set_session_cookie,
    verify_challenge_and_create_session,
)
from backend.auth.solana import (
    build_siws_challenge_message,
    decode_base58,
    encode_base58,
    validate_solana_public_key,
    verify_solana_signature,
)

__all__ = [
    "ADMIN_COOKIE_NAME_HTTP",
    "ADMIN_COOKIE_NAME_HTTPS",
    "AdminSessionContext",
    "AuthConfigurationError",
    "AuthError",
    "AuthForbiddenError",
    "AuthUnauthorizedError",
    "build_siws_challenge_message",
    "clear_session_cookie",
    "create_auth_challenge",
    "decode_base58",
    "encode_base58",
    "get_active_admin_session",
    "is_https_request",
    "revoke_admin_session",
    "set_session_cookie",
    "validate_solana_public_key",
    "verify_challenge_and_create_session",
    "verify_solana_signature",
]
