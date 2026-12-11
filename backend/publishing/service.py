"""Transactional orchestration for publishing approved reports to Telegram.

Flow:
1. Validate Telegram configuration upfront (before creating any publication row).
2. Acquire `SELECT ... FOR UPDATE` on `ai_reports`, verify `status == 'approved'`
   and no existing `pending` or `published` Telegram publication, insert a
   `pending` row in `report_publications`, and commit.
3. Call Telegram Bot API over HTTPS outside the database lock.
4. Finalize the `report_publications` row in a second short transaction:
   - Success -> `status='published'`, `external_ref`, `published_at`, and
     transition `ai_reports.status` to `'published'` (leaving `report_approvals`
     and `report_evidence` untouched).
   - Definite API/network error -> `status='failed'`, `error_message` (sanitized),
     leaving `ai_reports.status='approved'` so an intentional retry is possible.
   - Ambiguous timeout -> keep `status='pending'` with timeout `error_message`
     so duplicate protection blocks blind re-submission until verified.
"""

from datetime import datetime, timezone
import uuid
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.config import DatabaseSettings
from backend.models.intelligence import (
    AiReport,
    ReportApproval,
    ReportEvidence,
    ReportPublication,
)
from backend.publishing.telegram import (
    TelegramAmbiguousTimeoutError,
    TelegramConfigurationError,
    TelegramDestination,
    TelegramPublishError,
    TelegramPublisher,
    format_report_for_telegram,
)
from backend.repositories import reports as reports_repo


async def publish_report_to_telegram(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    report_id: uuid.UUID,
    settings: DatabaseSettings,
    destination: TelegramDestination = "channel",
    publisher: TelegramPublisher | None = None,
) -> tuple[AiReport, ReportPublication, list[ReportEvidence], list[ReportApproval], list[ReportPublication]]:
    """Publish an eligible report to the requested Telegram destination (`channel` or `private_chat`)."""
    try:
        settings.require_telegram_destination_config(destination)
    except ValueError as exc:
        raise TelegramConfigurationError(str(exc)) from exc

    active_publisher = publisher or TelegramPublisher(settings)

    # Phase A: Row-lock report, verify eligibility & no duplicate/in-flight publication for this destination, persist 'pending'.
    async with session_factory() as session:
        try:
            report, publication = await reports_repo.begin_report_publication(
                session,
                report_id=report_id,
                channel="telegram",
                destination=destination,
            )
            message_text = format_report_for_telegram(report)
            publication_id = publication.id
            await session.commit()
        except Exception:
            await session.rollback()
            raise

    # Phase B: External Telegram Bot API call (outside DB lock).
    try:
        send_result = await active_publisher.send_message(message_text, destination=destination)
    except TelegramAmbiguousTimeoutError as exc:
        async with session_factory() as session:
            await reports_repo.finalize_report_publication(
                session,
                publication_id=publication_id,
                report_id=report_id,
                status="pending",
                error_message=str(exc),
            )
            await session.commit()
        raise
    except TelegramPublishError as exc:
        async with session_factory() as session:
            await reports_repo.finalize_report_publication(
                session,
                publication_id=publication_id,
                report_id=report_id,
                status="failed",
                error_message=str(exc),
            )
            await session.commit()
        raise
    except Exception as exc:
        async with session_factory() as session:
            await reports_repo.finalize_report_publication(
                session,
                publication_id=publication_id,
                report_id=report_id,
                status="failed",
                error_message="Unexpected error during Telegram delivery.",
            )
            await session.commit()
        raise TelegramPublishError("Unexpected error during Telegram delivery.") from exc

    # Phase C: Finalize confirmed publication and transition report status -> 'published'.
    async with session_factory() as session:
        finalized_report, finalized_pub, evidence, approvals, publications = (
            await reports_repo.finalize_report_publication(
                session,
                publication_id=publication_id,
                report_id=report_id,
                status="published",
                external_ref=send_result.external_ref,
                published_at=send_result.sent_at or datetime.now(timezone.utc),
            )
        )
        await session.commit()
        return finalized_report, finalized_pub, evidence, approvals, publications
