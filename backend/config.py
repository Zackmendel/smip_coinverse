from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit
from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def mask_url(url: str) -> str:
    """Mask query parameters and credentials in a URL before logging or raising errors."""
    parts = urlsplit(url)
    netloc = parts.hostname or ""
    if parts.port:
        netloc = f"{netloc}:{parts.port}"
    query = "***" if parts.query else ""
    return urlunsplit((parts.scheme, netloc, parts.path, query, ""))


class DatabaseSettings(BaseSettings):
    """Database-only settings loaded from environment variables and .env.

    Allows Alembic migrations, DB health checks, and DB tests to run without
    requiring external provider API keys.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: SecretStr | None = None
    database_migration_url: SecretStr | None = None
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_echo: bool = False
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]
    gemini_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("GEMINI_API_KEY", "GEMINI_API"),
    )
    gemini_model: str = "gemini-3.8-flash"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    telegram_bot_token: SecretStr | None = None
    telegram_channel_chat_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("TELEGRAM_CHANNEL_CHAT_ID", "TELEGRAM_CHAT_ID"),
    )
    telegram_private_chat_id: SecretStr | None = None
    telegram_api_base_url: str = "https://api.telegram.org"
    telegram_timeout_seconds: float = 15.0
    auto_reports_enabled: bool = True
    auto_reports_max_per_cycle: int = 2
    auto_reports_max_per_day: int = 6
    auto_reports_event_cooldown_hours: int = 4
    auto_reports_max_attempts: int = 2
    auto_reports_retry_backoff_minutes: int = 60
    auto_reports_min_evidence_items: int = 2

    # --- V2.1 Pool Discovery, Probation, Eligibility & Retry/Backoff ---
    pool_discovery_sources: list[str] = ["trending_pools", "new_pools"]
    pool_discovery_max_pages: int = Field(default=2, ge=1, le=10)
    pool_discovery_max_results: int = Field(default=100, ge=1, le=500)
    pool_probation_max_pools: int = Field(default=100, ge=1, le=5000)
    pool_probation_min_observations: int = Field(default=4, ge=1, le=100)
    pool_probation_min_span_minutes: int = Field(default=120, ge=0, le=10080)
    pool_probation_max_hours: int = Field(default=48, ge=1, le=720)
    pool_eligibility_min_liquidity_usd: Decimal = Field(default=Decimal("10000"), ge=Decimal("0"))
    pool_eligibility_min_volume_24h_usd: Decimal = Field(default=Decimal("5000"), ge=Decimal("0"))
    pool_eligibility_min_txns_24h: int = Field(default=10, ge=0)
    pool_inactivity_grace_hours: int = Field(default=72, ge=1, le=720)
    pool_retry_base_backoff_minutes: int = Field(default=15, ge=1, le=1440)
    pool_retry_max_backoff_minutes: int = Field(default=360, ge=1, le=10080)
    pool_excluded_dex_slugs: list[str] = Field(default_factory=list)

    # --- V2.1 Monitoring Tiers, Request Budgets & Freshness SLA ---
    pool_monitor_tier1_cadence_minutes: int = Field(default=15, ge=5, le=120)
    pool_monitor_tier2_cadence_minutes: int = Field(default=30, ge=15, le=120)
    pool_monitor_tier3_cadence_minutes: int = Field(default=60, ge=15, le=240)
    pool_monitor_tier1_min_liquidity_usd: Decimal = Field(default=Decimal("250000"), ge=Decimal("0"))
    pool_monitor_tier1_min_volume_24h_usd: Decimal = Field(default=Decimal("100000"), ge=Decimal("0"))
    pool_monitor_max_multi_pool_requests_per_cycle: int = Field(default=6, ge=1, le=50)
    pool_monitor_tier1_reserved_slots: int = Field(default=60, ge=1, le=1000)
    pool_monitor_tier2_reserved_slots: int = Field(default=90, ge=1, le=1000)
    pool_monitor_tier3_reserved_slots: int = Field(default=30, ge=1, le=1000)
    pool_monitor_max_deep_details_per_cycle: int = Field(default=3, ge=0, le=20)
    pool_monitor_tier1_deep_detail_reserved: int = Field(default=2, ge=0, le=20)
    pool_monitor_tier2_deep_detail_reserved: int = Field(default=1, ge=0, le=20)
    pool_monitor_freshness_sla_minutes: int = Field(default=60, ge=5, le=1440)
    pool_monitor_freshness_tolerance_multiplier: float = Field(default=2.0, ge=1.0, le=5.0)

    # --- V2.3 Hierarchical Public Reporting & Cost Controls ---
    v2_public_reports_enabled: bool = True
    v2_daily_brief_cutoff_hour_utc: int = Field(default=0, ge=0, le=23)
    v2_weekly_review_weekday: int = Field(default=0, ge=0, le=6)
    v2_weekly_review_hour_utc: int = Field(default=8, ge=0, le=23)
    v2_public_reports_max_per_cycle: int = Field(default=3, ge=1, le=20)
    v2_public_reports_max_per_day: int = Field(default=16, ge=1, le=100)
    v2_price_movement_min_significance_score: Decimal = Field(
        default=Decimal("70"), ge=Decimal("0"), le=Decimal("100")
    )

    # --- V2.4 Single-Administrator Solana Wallet Authentication ---
    smip_admin_wallet_address: str | None = Field(default=None)
    smip_auth_session_secret: SecretStr | None = Field(default=None)
    smip_auth_session_ttl_hours: int = Field(default=12, ge=1, le=168)
    smip_auth_challenge_ttl_minutes: int = Field(default=5, ge=1, le=30)
    smip_auth_cookie_secure: bool | None = Field(default=None)
    smip_auth_trust_proxy_headers: bool = Field(default=False)

    # --- V2.6-C3 Subscriber Private Research Quotas & Pipeline Processing ---
    v2_subscriber_daily_research_quota: int = Field(default=5, ge=1, le=50)
    v2_subscriber_max_requests_per_cycle: int = Field(default=2, ge=1, le=20)
    v2_subscriber_request_lease_minutes: int = Field(default=15, ge=5, le=120)
    v2_subscriber_request_max_attempts: int = Field(default=2, ge=1, le=5)

    # --- V2.7-C1 Distributed PostgreSQL Rate Limiting ---
    smip_rate_limit_enabled: bool = Field(default=True)
    smip_rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600)
    smip_rate_limit_auth_challenge_ip_per_min: int = Field(default=10, ge=1, le=1000)
    smip_rate_limit_auth_challenge_wallet_per_min: int = Field(default=5, ge=1, le=1000)
    smip_rate_limit_auth_verify_ip_per_min: int = Field(default=10, ge=1, le=1000)
    smip_rate_limit_auth_verify_wallet_per_min: int = Field(default=5, ge=1, le=1000)
    smip_rate_limit_workspace_mutation_per_min: int = Field(default=60, ge=1, le=10000)
    smip_rate_limit_admin_mutation_per_min: int = Field(default=60, ge=1, le=10000)
    smip_rate_limit_public_get_per_min: int = Field(default=120, ge=1, le=10000)
    smip_rate_limit_public_get_failure_mode: str = Field(
        default="fallback_memory",
        pattern=r"^(fallback_memory|fail_closed)$",
    )

    @property
    def gemini_configured(self) -> bool:
        return bool(self.gemini_api_key and self.gemini_api_key.get_secret_value().strip())

    @property
    def telegram_bot_token_configured(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_bot_token.get_secret_value().strip())

    @property
    def telegram_channel_id_configured(self) -> bool:
        return bool(self.telegram_channel_chat_id and self.telegram_channel_chat_id.strip())

    @property
    def telegram_private_chat_id_configured(self) -> bool:
        return bool(
            self.telegram_private_chat_id and self.telegram_private_chat_id.get_secret_value().strip()
        )

    @property
    def telegram_destination_configured(self) -> bool:
        return self.telegram_channel_id_configured or self.telegram_private_chat_id_configured

    @property
    def telegram_channel_configured(self) -> bool:
        return self.telegram_bot_token_configured and self.telegram_channel_id_configured

    @property
    def telegram_private_chat_configured(self) -> bool:
        return self.telegram_bot_token_configured and self.telegram_private_chat_id_configured

    @property
    def telegram_configured(self) -> bool:
        return self.telegram_channel_configured or self.telegram_private_chat_configured

    def require_telegram_destination_config(self, destination: str) -> tuple[str, str]:
        if not self.telegram_bot_token_configured:
            raise ValueError("TELEGRAM_BOT_TOKEN is not configured.")
        assert self.telegram_bot_token is not None
        token = self.telegram_bot_token.get_secret_value().strip()

        if destination == "channel":
            if not self.telegram_channel_id_configured:
                raise ValueError("TELEGRAM_CHANNEL_CHAT_ID is not configured.")
            assert self.telegram_channel_chat_id is not None
            return token, self.telegram_channel_chat_id.strip()

        if destination == "private_chat":
            if not self.telegram_private_chat_id_configured:
                raise ValueError("TELEGRAM_PRIVATE_CHAT_ID is not configured.")
            assert self.telegram_private_chat_id is not None
            return token, self.telegram_private_chat_id.get_secret_value().strip()

        raise ValueError(f"Unsupported Telegram destination: {destination!r}")

    def require_telegram_config(self) -> tuple[str, str]:
        return self.require_telegram_destination_config("channel")

    def require_gemini_api_key(self) -> str:
        if self.gemini_api_key is None:
            raise ValueError("GEMINI_API (or GEMINI_API_KEY) is required for AI report generation.")
        return self.gemini_api_key.get_secret_value()

    def require_database_url(self) -> str:
        if self.database_url is None:
            raise ValueError("DATABASE_URL is required for database operations.")
        return self.database_url.get_secret_value()

    def require_migration_url(self) -> str:
        if self.database_migration_url is not None:
            return self.database_migration_url.get_secret_value()
        if self.database_url is not None:
            return self.database_url.get_secret_value()
        raise ValueError("DATABASE_MIGRATION_URL (or DATABASE_URL) is required for migrations.")

    @property
    def admin_auth_configured(self) -> bool:
        wallet = (self.smip_admin_wallet_address or "").strip()
        secret = (
            self.smip_auth_session_secret.get_secret_value().strip()
            if self.smip_auth_session_secret is not None
            else ""
        )
        return len(wallet) >= 32 and len(secret) >= 32

    def require_admin_auth_config(self) -> tuple[str, str]:
        """Return (admin_wallet_address, session_secret) or fail closed with an explicit message."""
        wallet = (self.smip_admin_wallet_address or "").strip()
        if not wallet:
            raise ValueError(
                "SMIP_ADMIN_WALLET_ADDRESS is not configured. Set the authorised Solana "
                "administrator wallet public key in .env."
            )
        if self.smip_auth_session_secret is None:
            raise ValueError(
                "SMIP_AUTH_SESSION_SECRET is not configured. Set a strong random secret "
                "(at least 32 characters) in .env."
            )
        secret = self.smip_auth_session_secret.get_secret_value().strip()
        if len(secret) < 32:
            raise ValueError(
                "SMIP_AUTH_SESSION_SECRET must be at least 32 characters long."
            )
        return wallet, secret


class Settings(DatabaseSettings):
    """Full application settings loaded from environment variables and .env."""

    coingecko_api_key: SecretStr
    coingecko_base_url: str = "https://pro-api.coingecko.com/api/v3/"
    coingecko_onchain_base_url: str = "https://pro-api.coingecko.com/api/v3/onchain"
    geckoterminal_base_url: str = "https://api.geckoterminal.com/api/v2"
    solana_rpc_url: SecretStr


def get_database_settings() -> DatabaseSettings:
    """Instantiate and validate database settings."""
    return DatabaseSettings()


def get_settings() -> Settings:
    """Instantiate and validate full application settings at startup."""
    return Settings()
