from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from teacher_helper.config import get_settings, parse_admin_emails
from teacher_helper.infrastructure.db.models import UserORM, UserRole
from teacher_helper.infrastructure.db.session import async_session_factory
from teacher_helper.infrastructure.resend_mail import notify_pending_account
from teacher_helper.security.erased_identities import is_erased_identity
from teacher_helper.security.neon_auth_jwt import extract_user_id_from_payload, verify_neon_access_token

security = HTTPBearer(auto_error=False)

ACCOUNT_EMAIL_CONFLICT = {
    "code": "account_email_conflict",
    "message": "Ten e-mail należy do innego konta. Skontaktuj się z administratorem.",
}

ACCOUNT_PENDING_APPROVAL = {
    "code": "account_pending_approval",
    "message": "Konto oczekuje na akceptację administratora.",
}


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        yield session


DbSession = Annotated[AsyncSession, Depends(get_db_session)]


def _resolve_role_for_email(email: str) -> UserRole:
    allowed = parse_admin_emails(get_settings().admin_emails)
    if not allowed:
        return UserRole.teacher
    return UserRole.admin if email.strip().lower() in allowed else UserRole.teacher


def initial_is_approved_for_email(email: str) -> bool:
    allowed = parse_admin_emails(get_settings().admin_emails)
    if not allowed:
        return False
    return email.strip().lower() in allowed


def require_approved_user(user: UserORM) -> UserORM:
    if not user.is_approved:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=ACCOUNT_PENDING_APPROVAL)
    return user


def _apply_admin_email_policy(user: UserORM, email: str) -> None:
    allowed = parse_admin_emails(get_settings().admin_emails)
    if not allowed:
        return
    normalized = email.strip().lower()
    if normalized in allowed:
        user.role = UserRole.admin
    elif user.role == UserRole.admin:
        user.role = UserRole.teacher


async def _ensure_user_profile(session: AsyncSession, user_id: UUID, email: str | None) -> tuple[UserORM, bool]:
    user = await session.get(UserORM, user_id)
    if user is not None:
        if email:
            _apply_admin_email_policy(user, email)
        return user, False
    if not email:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Brak e-mail w tokenie — nie można utworzyć profilu")
    user = UserORM(
        id=user_id,
        email=email.lower(),
        hashed_password=None,
        role=_resolve_role_for_email(email),
        is_approved=initial_is_approved_for_email(email),
        approval_notification_status="sent" if initial_is_approved_for_email(email) else "pending",
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError:
        await session.rollback()
        user = await session.get(UserORM, user_id)
        if user is None:
            # Ten sam e-mail, inne `sub` (np. konto Neon Auth założone od nowa po niepełnym usunięciu).
            raise HTTPException(status.HTTP_409_CONFLICT, detail=ACCOUNT_EMAIL_CONFLICT) from None
        if email:
            _apply_admin_email_policy(user, email)
        return user, False
    return user, True


async def _notify_new_pending_account(session: AsyncSession, user: UserORM) -> None:
    if user.is_approved:
        return
    try:
        await notify_pending_account(user.email)
        user.approval_notification_status = "sent"
        user.approval_notification_sent_at = datetime.now(timezone.utc)
        user.approval_notification_error = None
    except Exception as exc:
        user.approval_notification_status = "failed"
        user.approval_notification_error = str(exc)[:500]
    await session.commit()


async def get_current_user(
    session: DbSession,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(security)],
) -> UserORM:
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Wymagany nagłówek Authorization: Bearer")

    try:
        payload = await verify_neon_access_token(creds.credentials)
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="Logowanie nie jest skonfigurowane") from exc
    if payload is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Nieprawidłowy token")
    uid = extract_user_id_from_payload(payload)
    if is_erased_identity(uid):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Konto zostało usunięte")
    email = payload.get("email")
    if isinstance(email, str):
        user, created = await _ensure_user_profile(session, uid, email)
    else:
        user = await session.get(UserORM, uid)
        created = False
        if user is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Profil użytkownika nie istnieje")
    await session.commit()
    if created:
        await _notify_new_pending_account(session, user)
    return user


CurrentUser = Annotated[UserORM, Depends(get_current_user)]


async def require_approved(user: CurrentUser) -> UserORM:
    return require_approved_user(user)


ApprovedUser = Annotated[UserORM, Depends(require_approved)]


async def require_admin(user: ApprovedUser) -> UserORM:
    if user.role != UserRole.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Wymagana rola administratora")
    return user


AdminUser = Annotated[UserORM, Depends(require_admin)]
