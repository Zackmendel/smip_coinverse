"""Telegram Bot API publishing client and message formatter for approved SMIP reports.

Security & reliability invariants:
- The bot token is loaded exclusively via Pydantic `SecretStr` on the backend.
- The token is NEVER logged, NEVER included in exception messages, and NEVER
  returned to API callers (even if `httpx` includes the request URL in an error).
- Requests enforce an explicit timeout and NEVER retry blindly after an
  ambiguous timeout where Telegram may already have accepted the message.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import html
import logging
import re
from typing import Any, Literal
import httpx

from backend.config import DatabaseSettings
from backend.models.intelligence import AiReport

logger = logging.getLogger(__name__)

TelegramDestination = Literal["channel", "private_chat"]
TELEGRAM_MAX_MESSAGE_LENGTH = 4096
_BOT_URL_TOKEN_RE = re.compile(r"/bot[^/\s]+/")


class _TelegramUrlTokenFilter(logging.Filter):
    """Redact Telegram `/bot<token>/` path segments from httpx/httpcore log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "/bot" in record.msg:
            record.msg = _BOT_URL_TOKEN_RE.sub("/bot[REDACTED]/", record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    _BOT_URL_TOKEN_RE.sub("/bot[REDACTED]/", str(arg))
                    if isinstance(arg, (str, httpx.URL)) and "/bot" in str(arg)
                    else arg
                    for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: _BOT_URL_TOKEN_RE.sub("/bot[REDACTED]/", str(v))
                    if isinstance(v, (str, httpx.URL)) and "/bot" in str(v)
                    else v
                    for k, v in record.args.items()
                }
        return True


def _install_httpx_token_filter() -> None:
    for logger_name in ("httpx", "httpcore"):
        target = logging.getLogger(logger_name)
        if not any(isinstance(f, _TelegramUrlTokenFilter) for f in target.filters):
            target.addFilter(_TelegramUrlTokenFilter())


_install_httpx_token_filter()


class TelegramConfigurationError(RuntimeError):
    """Raised when TELEGRAM_BOT_TOKEN or TELEGRAM_CHANNEL_CHAT_ID is missing."""


class TelegramPublishError(RuntimeError):
    """Raised when Telegram returns an API error or a definitive network failure occurs."""


class TelegramAmbiguousTimeoutError(TelegramPublishError):
    """Raised on request timeout where Telegram may already have accepted the message."""


@dataclass(frozen=True, slots=True)
class TelegramSendResult:
    destination: TelegramDestination
    message_id: int
    sent_at: datetime

    @property
    def external_ref(self) -> str:
        """Return destination-scoped message reference without exposing raw chat IDs."""
        return f"telegram:{self.destination}:msg:{self.message_id}"


def _scrub_secrets(text: str, secrets: tuple[str, ...]) -> str:
    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _format_utc(iso_or_dt: Any) -> str:
    if isinstance(iso_or_dt, datetime):
        dt = iso_or_dt.astimezone(timezone.utc)
        return dt.strftime("%Y-%m-%d %H:%M UTC")
    if isinstance(iso_or_dt, str) and iso_or_dt.strip():
        try:
            dt = datetime.fromisoformat(iso_or_dt.replace("Z", "+00:00")).astimezone(timezone.utc)
            return dt.strftime("%Y-%m-%d %H:%M UTC")
        except ValueError:
            return iso_or_dt.strip()
    return "Unspecified"


def format_report_for_telegram(report: AiReport) -> str:
    """Format a validated, approved AiReport into a readable Telegram HTML message.

    Uses only persisted report fields and enforces Telegram's 4096-character limit.
    All dynamic text is HTML-escaped so symbols/underscores never break formatting.
    """
    content = report.report_json if isinstance(report.report_json, dict) else {}
    title = str(content.get("title") or report.title or "SMIP Research Report").strip()
    as_of = _format_utc(content.get("as_of") or report.generated_at)
    confidence = str(content.get("confidence") or "unspecified").upper()
    freshness = str(content.get("report_freshness") or "")
    summary = str(content.get("executive_summary") or "").strip()

    lines: list[str] = [
        f"<b>SMIP Research Brief — {html.escape(title)}</b>",
        (
            f"Scope: <code>{html.escape(str(report.scope_type).upper())}</code> | "
            f"As of: <code>{html.escape(as_of)}</code> | "
            f"Confidence: <code>{html.escape(confidence)}</code>"
        ),
    ]

    if freshness == "historical_stale":
        lines.append(
            "<i>Freshness notice: Based on historical snapshot data (outside live freshness SLA).</i>"
        )

    if summary:
        lines.extend(["", html.escape(summary)])

    raw_observations = content.get("key_observations")
    if isinstance(raw_observations, list):
        facts = [
            str(obs.get("statement", "")).strip()
            for obs in raw_observations
            if isinstance(obs, dict)
            and obs.get("classification") == "fact"
            and str(obs.get("statement", "")).strip()
        ][:3]
        if facts:
            lines.extend(["", "<b>Key Measured Observations:</b>"])
            for fact in facts:
                lines.append(f"• {html.escape(fact)}")

    raw_limitations = content.get("limitations")
    if isinstance(raw_limitations, list):
        first_lim = next(
            (str(lim).strip() for lim in raw_limitations if str(lim).strip()),
            None,
        )
        if first_lim:
            lines.extend(["", f"<i>Caveat: {html.escape(first_lim)}</i>"])

    lines.extend(["", "<i>Source: SMIP — Evidence-backed, human-reviewed Solana research.</i>"])

    message = "\n".join(lines)
    if len(message) <= TELEGRAM_MAX_MESSAGE_LENGTH:
        return message

    suffix = "\n… [truncated to Telegram 4096-character limit]"
    return message[: TELEGRAM_MAX_MESSAGE_LENGTH - len(suffix)].rstrip() + suffix


def format_subscriber_telegram_preview(report: AiReport) -> tuple[str, bool]:
    """Render a Telegram HTML preview for a subscriber's private report.

    If the subscriber has saved a `subscriber_social_draft`, renders that HTML-escaped
    draft within Telegram's 4096-character limit; otherwise falls back to the standard
    validated report formatter. Returns `(preview_html, uses_custom_draft)`.
    """
    content = report.report_json if isinstance(report.report_json, dict) else {}
    custom_draft = content.get("subscriber_social_draft")
    if isinstance(custom_draft, str) and custom_draft.strip():
        escaped = html.escape(custom_draft.strip())
        if len(escaped) <= TELEGRAM_MAX_MESSAGE_LENGTH:
            return escaped, True
        suffix = "\n… [truncated to Telegram 4096-character limit]"
        return escaped[: TELEGRAM_MAX_MESSAGE_LENGTH - len(suffix)].rstrip() + suffix, True
    return format_report_for_telegram(report), False


class TelegramPublisher:
    """HTTPS client for Telegram Bot API `sendMessage`."""

    def __init__(
        self,
        settings: DatabaseSettings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._http_client = http_client

    async def send_message(
        self,
        text: str,
        *,
        destination: TelegramDestination = "channel",
    ) -> TelegramSendResult:
        try:
            bot_token, chat_id = self._settings.require_telegram_destination_config(destination)
        except ValueError as exc:
            raise TelegramConfigurationError(str(exc)) from exc

        base = self._settings.telegram_api_base_url.rstrip("/")
        if not base.startswith("https://"):
            raise TelegramConfigurationError("Telegram API base URL must use HTTPS.")

        url = f"{base}/bot{bot_token}/sendMessage"
        payload = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        timeout = httpx.Timeout(self._settings.telegram_timeout_seconds)
        secrets = (bot_token, chat_id)

        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=timeout)
        try:
            response = await client.post(url, json=payload, timeout=timeout)
        except httpx.TimeoutException:
            logger.warning(
                "Telegram sendMessage (%s) timed out after %.1fs",
                destination,
                self._settings.telegram_timeout_seconds,
            )
            raise TelegramAmbiguousTimeoutError(
                "Telegram request timed out; delivery state is ambiguous. "
                "Verify the destination before retrying."
            ) from None
        except httpx.HTTPError as exc:
            safe_msg = _scrub_secrets(str(exc), secrets)
            logger.warning("Telegram sendMessage (%s) network error: %s", destination, safe_msg)
            raise TelegramPublishError(f"Telegram network error: {safe_msg}") from None
        finally:
            if owns_client:
                await client.aclose()

        try:
            body = response.json()
        except ValueError:
            body = None

        if response.status_code >= 400 or not isinstance(body, dict) or not body.get("ok"):
            desc = (
                str(body.get("description"))
                if isinstance(body, dict) and body.get("description")
                else f"HTTP {response.status_code}"
            )
            safe_desc = _scrub_secrets(desc, secrets)
            logger.warning(
                "Telegram API rejected sendMessage (%s, status=%s): %s",
                destination,
                response.status_code,
                safe_desc,
            )
            raise TelegramPublishError(f"Telegram API error ({response.status_code}): {safe_desc}")

        result = body.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("message_id"), int):
            raise TelegramPublishError("Telegram API returned success without a valid message_id.")

        return TelegramSendResult(
            destination=destination,
            message_id=result["message_id"],
            sent_at=datetime.now(timezone.utc),
        )
