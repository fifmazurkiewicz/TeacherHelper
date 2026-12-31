from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from io import BytesIO
from pathlib import PurePosixPath
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
from fastapi import APIRouter, HTTPException, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, select

from teacher_helper.adapters.http.deps import ApprovedUser, DbSession
from teacher_helper.adapters.http.schemas import AccountDeleteRequest, AiDisclosureResponse
from teacher_helper.config import get_settings
from teacher_helper.infrastructure.db.file_cleanup import queue_delete
from teacher_helper.infrastructure.db.models import (
    AiReadAuditORM,
    ConversationORM,
    FileAssetORM,
    FileCleanupORM,
    LlmUsageLogORM,
    MessageORM,
    ProjectORM,
    TopicORM,
    UserORM,
)
from teacher_helper.infrastructure.db.session import async_session_factory
from teacher_helper.infrastructure.file_workers import run_file_work
from teacher_helper.infrastructure.jobs import GenerationJobORM, JobStatus
from teacher_helper.infrastructure.storage.factory import get_storage
from teacher_helper.infrastructure.system_incidents import record_system_incident
from teacher_helper.security.erased_identities import mark_identity_erased

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/privacy", tags=["privacy"])
AI_DISCLOSURE_VERSION = "2026-09-13"
DELETE_CONFIRMATION = "USUŃ MOJE KONTO"
DELETE_CONVERSATIONS_CONFIRMATION = "USUŃ ROZMOWY"
DELETE_MATERIALS_CONFIRMATION = "USUŃ MATERIAŁY"


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _rows(items: list[object], *fields: str) -> list[dict[str, object]]:
    return [{field: getattr(item, field) for field in fields} for item in items]


async def _ensure_no_active_generation(session: DbSession, user_id: UUID) -> None:
    active = await session.scalar(
        select(GenerationJobORM.id).where(
            GenerationJobORM.user_id == user_id,
            GenerationJobORM.status.in_((JobStatus.pending.value, JobStatus.running.value)),
        ).limit(1)
    )
    if active is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Poczekaj na zakończenie aktywnego generowania przed usunięciem danych.",
        )


@router.get("/ai-disclosure", response_model=AiDisclosureResponse)
async def ai_disclosure(user: ApprovedUser) -> AiDisclosureResponse:
    return AiDisclosureResponse(
        current_version=AI_DISCLOSURE_VERSION,
        acknowledged=user.ai_disclosure_version == AI_DISCLOSURE_VERSION,
        acknowledged_at=user.ai_disclosure_acknowledged_at,
    )


@router.post("/ai-disclosure", response_model=AiDisclosureResponse)
async def acknowledge_ai_disclosure(session: DbSession, user: ApprovedUser) -> AiDisclosureResponse:
    user.ai_disclosure_version = AI_DISCLOSURE_VERSION
    user.ai_disclosure_acknowledged_at = datetime.now(timezone.utc)
    await session.commit()
    return AiDisclosureResponse(
        current_version=AI_DISCLOSURE_VERSION,
        acknowledged=True,
        acknowledged_at=user.ai_disclosure_acknowledged_at,
    )


@router.get("/export")
async def export_my_data(session: DbSession, user: ApprovedUser) -> StreamingResponse:
    projects = list((await session.scalars(select(ProjectORM).where(ProjectORM.user_id == user.id))).all())
    topics = list((await session.scalars(select(TopicORM).where(TopicORM.user_id == user.id))).all())
    conversations = list(
        (await session.scalars(select(ConversationORM).where(ConversationORM.user_id == user.id))).all()
    )
    conversation_ids = [row.id for row in conversations]
    messages = (
        list((await session.scalars(select(MessageORM).where(MessageORM.conversation_id.in_(conversation_ids)))).all())
        if conversation_ids
        else []
    )
    files = list((await session.scalars(select(FileAssetORM).where(FileAssetORM.user_id == user.id))).all())
    audits = list((await session.scalars(select(AiReadAuditORM).where(AiReadAuditORM.user_id == user.id))).all())
    usage = list((await session.scalars(select(LlmUsageLogORM).where(LlmUsageLogORM.user_id == user.id))).all())

    manifest = {
        "exported_at": datetime.now(timezone.utc),
        "account": {
            "id": user.id,
            "email": user.email,
            "display_name": user.display_name,
            "role": user.role,
            "created_at": user.created_at,
            "ai_disclosure_version": user.ai_disclosure_version,
            "ai_disclosure_acknowledged_at": user.ai_disclosure_acknowledged_at,
        },
        "projects": _rows(projects, "id", "name", "description", "created_at"),
        "topics": _rows(topics, "id", "name", "description", "created_at"),
        "conversations": _rows(conversations, "id", "project_id", "title", "created_at", "updated_at"),
        "messages": _rows(messages, "id", "conversation_id", "role", "content", "extra", "created_at"),
        "files": _rows(
            files, "id", "project_id", "topic_id", "name", "category", "mime_type", "version", "size_bytes", "created_at"
        ),
        "ai_read_audit": _rows(audits, "id", "file_asset_id", "purpose", "created_at"),
        "llm_usage": _rows(
            usage, "id", "provider", "model", "call_kind", "module_name", "prompt_tokens", "completion_tokens", "total_tokens", "cost_usd", "created_at"
        ),
    }

    output = BytesIO()
    storage = get_storage()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        manifest_json = json.dumps(manifest, ensure_ascii=False, indent=2, default=_json_default)
        await run_file_work(archive.writestr, "teacher-helper-data.json", manifest_json)
        for file_row in files:
            try:
                content = await storage.get(file_row.storage_key)
            except Exception:
                continue
            safe_name = PurePosixPath(file_row.name).name or str(file_row.id)
            await run_file_work(archive.writestr, f"files/{file_row.id}-{safe_name}", content)
    output.seek(0)
    headers = {"Content-Disposition": 'attachment; filename="teacher-helper-data.zip"'}
    return StreamingResponse(output, media_type="application/zip", headers=headers)


IDENTITY_DELETE_FAILED = "Nie udało się usunąć konta uwierzytelniania. Dane konta zostały zachowane; spróbuj ponownie."
IDENTITY_DELETE_UNKNOWN = (
    "Nie wiadomo, czy konto uwierzytelniania zostało usunięte. Dane konta zostały zachowane; "
    "skontaktuj się z administratorem."
)


def _neon_auth_branch_url() -> str:
    """Adres Neon API gałęzi z Neon Auth; 503, gdy brakuje konfiguracji."""
    settings = get_settings()
    if not (settings.neon_api_key and settings.neon_project_id and settings.neon_branch_id):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="Usuwanie konta jest chwilowo niedostępne")
    base = settings.neon_api_base_url.rstrip("/")
    return f"{base}/projects/{settings.neon_project_id}/branches/{settings.neon_branch_id}/auth"


def _neon_identity_delete_url(user_id: UUID) -> str:
    return f"{_neon_auth_branch_url()}/users/{user_id}"


async def _delete_neon_identity(user_id: UUID) -> None:
    """Usuwa użytkownika Neon Auth: jedno wywołanie DELETE, bez ponowień (operacja nieodwracalna).

    404 oznacza „już usunięty” tylko wtedy, gdy gałąź z Neon Auth istnieje — błędny projekt lub gałąź
    też zwracają 404 i nie mogą być uznane za usunięcie (RODO).
    """
    headers = {"Authorization": f"Bearer {get_settings().neon_api_key}", "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.delete(_neon_identity_delete_url(user_id), headers=headers)
            if response.status_code in (200, 204):
                return
            if response.status_code == 404:
                branch = await client.get(_neon_auth_branch_url(), headers=headers)
                if branch.status_code == 200:
                    return
    except httpx.HTTPError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=IDENTITY_DELETE_UNKNOWN) from exc
    raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=IDENTITY_DELETE_FAILED)


async def _record_incomplete_erasure(user_id: UUID, error_type: str) -> None:
    """Incydent dla administratora (bez treści użytkownika): profil do ręcznego usunięcia."""
    try:
        async with async_session_factory() as incident_session:
            await record_system_incident(
                incident_session,
                event_type="account_erasure_incomplete",
                severity="critical",
                title="Usunięcie konta: logowanie usunięte, profil w bazie pozostał",
                detail={"user_id": str(user_id), "error_type": error_type},
            )
            await incident_session.commit()
    except Exception:
        logger.exception("Nie udało się zapisać incydentu account_erasure_incomplete")


@router.delete("/account", response_model=None)
async def delete_my_account(session: DbSession, user: ApprovedUser, body: AccountDeleteRequest) -> Response:
    if body.confirmation != DELETE_CONFIRMATION:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=f'Wpisz dokładnie: {DELETE_CONFIRMATION}')

    await _ensure_no_active_generation(session, user.id)
    _neon_auth_branch_url()  # 503 przed usunięciem czegokolwiek, gdy brak konfiguracji Neon API
    user_id = user.id
    files = list((await session.scalars(select(FileAssetORM).where(FileAssetORM.user_id == user_id))).all())
    storage = get_storage()
    # Objects whose rows are already gone (or never committed) still belong to this account.
    pending = await session.scalars(
        select(FileCleanupORM.storage_key).where(FileCleanupORM.storage_key.like(f"u/{user_id}/%"))
    )
    names = {key: "oczekującego na usunięcie" for key in pending.all()}
    names |= {file_row.storage_key: file_row.name for file_row in files}
    for key, name in names.items():
        try:
            await storage.delete(key)
        except Exception as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=f"Nie udało się usunąć pliku {name}") from exc

    # Profil usuwany w transakcji przed wywołaniem Neon: błąd bazy nie zostawi konta bez logowania,
    # a błąd Neon cofa usunięcie profilu (użytkownik może spróbować ponownie).
    await session.execute(delete(UserORM).where(UserORM.id == user_id))
    await session.flush()
    try:
        await _delete_neon_identity(user_id)
    except HTTPException:
        await session.rollback()
        raise
    mark_identity_erased(user_id)
    try:
        await session.commit()
    except Exception as exc:
        await session.rollback()
        logger.error("Konto %s usunięte w Neon Auth, ale nie w bazie: %s", user_id, type(exc).__name__)
        await _record_incomplete_erasure(user_id, type(exc).__name__)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Logowanie usunięte, ale dane konta nie zostały skasowane. Administrator dokończy usunięcie.",
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/conversations", response_model=None)
async def delete_all_conversations(
    session: DbSession, user: ApprovedUser, body: AccountDeleteRequest
) -> Response:
    if body.confirmation != DELETE_CONVERSATIONS_CONFIRMATION:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Wymagane potwierdzenie: {DELETE_CONVERSATIONS_CONFIRMATION}",
        )
    await _ensure_no_active_generation(session, user.id)
    await session.execute(delete(ConversationORM).where(ConversationORM.user_id == user.id))
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/materials", response_model=None)
async def delete_all_materials(session: DbSession, user: ApprovedUser, body: AccountDeleteRequest) -> Response:
    if body.confirmation != DELETE_MATERIALS_CONFIRMATION:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Wymagane potwierdzenie: {DELETE_MATERIALS_CONFIRMATION}",
        )
    await _ensure_no_active_generation(session, user.id)
    # Objects are removed only after this commit. RETURNING covers rows added meanwhile.
    removed = delete(FileAssetORM).where(FileAssetORM.user_id == user.id).returning(FileAssetORM.storage_key)
    for key in (await session.scalars(removed)).all():
        await queue_delete(session, key)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
