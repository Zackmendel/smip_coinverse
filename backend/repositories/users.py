"""User allowlist repository, bootstrap admin reconciliation, and tenant-ownership helpers (V2.6)."""

from datetime import datetime, timezone
import hmac
from typing import Any, TypeVar
import uuid

from sqlalchemy import desc, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.auth import AdminAuthSession
from backend.models.workspace import ALLOWED_USER_ROLES, User

ModelT = TypeVar("ModelT")


def _validate_wallet_address(wallet_address: str) -> bytes:
    from backend.auth.solana import validate_solana_public_key

    return validate_solana_public_key(wallet_address)


class BootstrapAdminProtectionError(ValueError):
    """Raised when attempting to deactivate or demote the configured bootstrap administrator."""


class UserNotFoundError(LookupError):
    """Raised when a target user does not exist."""


class DuplicateWalletError(ValueError):
    """Raised when adding a wallet address that is already registered."""


async def reconcile_bootstrap_admin(
    session: AsyncSession,
    *,
    admin_wallet_address: str,
    now_utc: datetime | None = None,
) -> User:
    """Idempotently provision/reconcile `SMIP_ADMIN_WALLET_ADDRESS` as an active admin user."""
    clean_wallet = admin_wallet_address.strip()
    _validate_wallet_address(clean_wallet)
    now = now_utc or datetime.now(timezone.utc)

    stmt = (
        pg_insert(User)
        .values(
            wallet_address=clean_wallet,
            role="admin",
            display_label="Bootstrap Administrator",
            is_active=True,
            deactivated_at=None,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[User.wallet_address],
            set_={
                "role": "admin",
                "is_active": True,
                "deactivated_at": None,
                "updated_at": now,
            },
        )
        .returning(User)
    )
    user = (await session.execute(stmt)).scalar_one()
    return user


async def get_user_by_id(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    return (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()


async def get_user_by_wallet(session: AsyncSession, wallet_address: str) -> User | None:
    clean = wallet_address.strip()
    return (
        await session.execute(select(User).where(User.wallet_address == clean))
    ).scalar_one_or_none()


async def list_users(
    session: AsyncSession,
    *,
    role: str | None = None,
    active_only: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[User], int]:
    bounded_limit = max(1, min(limit, 500))
    bounded_offset = max(0, offset)

    base = select(User)
    if role is not None:
        base = base.where(User.role == role)
    if active_only:
        base = base.where(User.is_active.is_(True))

    total = int((await session.execute(select(func.count()).select_from(base.subquery()))).scalar_one())
    rows = (
        await session.execute(
            base.order_by(desc(User.created_at), User.id).limit(bounded_limit).offset(bounded_offset)
        )
    ).scalars().all()
    return list(rows), total


async def create_user(
    session: AsyncSession,
    *,
    wallet_address: str,
    role: str = "subscriber",
    display_label: str | None = None,
) -> User:
    clean_wallet = wallet_address.strip()
    _validate_wallet_address(clean_wallet)
    if role not in ALLOWED_USER_ROLES:
        raise ValueError(f"Unsupported user role: {role!r}")

    existing = await get_user_by_wallet(session, clean_wallet)
    if existing is not None:
        raise DuplicateWalletError(f"Wallet address {clean_wallet!r} is already registered.")

    clean_label = display_label.strip() if isinstance(display_label, str) and display_label.strip() else None
    user = User(
        wallet_address=clean_wallet,
        role=role,
        display_label=clean_label,
        is_active=True,
        deactivated_at=None,
    )
    session.add(user)
    await session.flush()
    return user


async def update_user(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    bootstrap_admin_wallet: str,
    display_label: str | None = None,
    update_display_label: bool = False,
    role: str | None = None,
    now_utc: datetime | None = None,
) -> User:
    user = await get_user_by_id(session, user_id)
    if user is None:
        raise UserNotFoundError("User not found.")

    if role is not None:
        if role not in ALLOWED_USER_ROLES:
            raise ValueError(f"Unsupported user role: {role!r}")
        if hmac.compare_digest(user.wallet_address, bootstrap_admin_wallet.strip()) and role != "admin":
            raise BootstrapAdminProtectionError(
                "Cannot demote the configured bootstrap administrator wallet."
            )
        user.role = role

    if update_display_label:
        user.display_label = (
            display_label.strip() if isinstance(display_label, str) and display_label.strip() else None
        )

    user.updated_at = now_utc or datetime.now(timezone.utc)
    await session.flush()
    return user


async def deactivate_user_and_revoke_sessions(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    bootstrap_admin_wallet: str,
    now_utc: datetime | None = None,
) -> tuple[User, int]:
    """Deactivate a user account and immediately revoke all active sessions."""
    user = await get_user_by_id(session, user_id)
    if user is None:
        raise UserNotFoundError("User not found.")

    if hmac.compare_digest(user.wallet_address, bootstrap_admin_wallet.strip()):
        raise BootstrapAdminProtectionError(
            "Cannot deactivate the configured bootstrap administrator wallet."
        )

    now = now_utc or datetime.now(timezone.utc)
    user.is_active = False
    user.deactivated_at = user.deactivated_at or now
    user.updated_at = now

    revoked_result = await session.execute(
        update(AdminAuthSession)
        .where(
            AdminAuthSession.user_id == user.id,
            AdminAuthSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await session.flush()
    return user, int(revoked_result.rowcount or 0)


async def reactivate_user(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    now_utc: datetime | None = None,
) -> User:
    user = await get_user_by_id(session, user_id)
    if user is None:
        raise UserNotFoundError("User not found.")

    now = now_utc or datetime.now(timezone.utc)
    user.is_active = True
    user.deactivated_at = None
    user.updated_at = now
    await session.flush()
    return user


async def get_owned_record(
    session: AsyncSession,
    model_cls: type[ModelT],
    *,
    record_id: Any,
    owner_user_id: uuid.UUID,
    owner_column: str = "user_id",
) -> ModelT | None:
    """Fetch a single tenant-scoped record strictly owned by `owner_user_id` (or None)."""
    id_col = getattr(model_cls, "id")
    owner_col = getattr(model_cls, owner_column)
    stmt = select(model_cls).where(id_col == record_id, owner_col == owner_user_id)
    return (await session.execute(stmt)).scalar_one_or_none()
