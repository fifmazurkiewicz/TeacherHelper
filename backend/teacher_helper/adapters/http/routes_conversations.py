from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, HTTPException, Query, Response, status
from sqlalchemy import select, tuple_

from teacher_helper.adapters.http.deps import ApprovedUser, DbSession
from teacher_helper.adapters.http.schemas import (
    ConversationActiveJobResponse,
    ConversationCreate,
    ConversationPatch,
    ConversationResponse,
    MessageResponse,
)
from teacher_helper.infrastructure.db.models import ConversationORM, MessageORM, ProjectORM
from teacher_helper.infrastructure.jobs import find_active_chat_job_for_conversation

router = APIRouter(prefix="/v1/conversations", tags=["conversations"])


def _conv_out(c: ConversationORM) -> ConversationResponse:
    return ConversationResponse(
        id=c.id,
        title=c.title.strip() or "Nowa rozmowa",
        project_id=c.project_id,
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


@router.get("", response_model=list[ConversationResponse])
async def list_conversations(
    session: DbSession,
    user: ApprovedUser,
    limit: int | None = Query(None, ge=1, le=200),
    before_updated_at: datetime | None = None,
    before_id: UUID | None = None,
) -> list[ConversationResponse]:
    """Bez ``limit`` — pełna lista (starszy frontend). Kursor = ``updated_at`` i ``id`` ostatniej pozycji strony."""
    if (before_updated_at is None) != (before_id is None):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Niepełny kursor")
    stmt = (
        select(ConversationORM)
        .where(ConversationORM.user_id == user.id)
        .order_by(ConversationORM.updated_at.desc(), ConversationORM.id.desc())
        .limit(limit)
    )
    if before_id is not None:
        key = tuple_(ConversationORM.updated_at, ConversationORM.id)
        stmt = stmt.where(key < tuple_(before_updated_at, before_id))
    rows = (await session.scalars(stmt)).all()
    return [_conv_out(c) for c in rows]


@router.post("", response_model=ConversationResponse)
async def create_conversation(
    session: DbSession,
    user: ApprovedUser,
    body: ConversationCreate | None = Body(None),
) -> ConversationResponse:
    payload = body if body is not None else ConversationCreate()
    title = (payload.title.strip() if payload.title else "") or ""
    c = ConversationORM(id=uuid4(), user_id=user.id, title=title)
    session.add(c)
    await session.commit()
    await session.refresh(c)
    return _conv_out(c)


@router.get("/{conversation_id}/active-job", response_model=ConversationActiveJobResponse | None)
async def get_conversation_active_job(
    session: DbSession, user: ApprovedUser, conversation_id: UUID,
) -> ConversationActiveJobResponse | None:
    """Zwraca trwające zadanie czatu (pending/running) — frontend wznawia polling po odświeżeniu strony."""
    c = await session.get(ConversationORM, conversation_id)
    if not c or c.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Rozmowa nie znaleziona")
    job = await find_active_chat_job_for_conversation(
        session, user_id=user.id, conversation_id=conversation_id,
    )
    if job is None:
        return None
    preview: str | None = None
    if isinstance(job.payload, dict):
        raw = job.payload.get("message")
        if isinstance(raw, str) and raw.strip():
            preview = raw.strip()
    return ConversationActiveJobResponse(
        job_id=job.id,
        status=job.status,
        message_preview=preview,
    )


@router.get("/{conversation_id}/messages", response_model=list[MessageResponse])
async def list_messages(
    session: DbSession,
    user: ApprovedUser,
    conversation_id: UUID,
    limit: int | None = Query(None, ge=1, le=200),
    after: UUID | None = None,
    before: UUID | None = None,
) -> list[MessageORM]:
    """Zawsze rosnąco. ``after`` — przyrost po kursorze; inaczej ``limit`` wybiera najnowsze (opcjonalnie przed ``before``)."""
    c = await session.get(ConversationORM, conversation_id)
    if not c or c.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Rozmowa nie znaleziona")
    if after is not None and before is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Podaj tylko jeden kursor")
    stmt = select(MessageORM).where(MessageORM.conversation_id == conversation_id)
    key = tuple_(MessageORM.created_at, MessageORM.id)
    cursor_id = after or before
    if cursor_id is not None:
        cursor = await session.get(MessageORM, cursor_id)
        if cursor is None or cursor.conversation_id != conversation_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Nieprawidłowy kursor")
        position = tuple_(cursor.created_at, cursor.id)
        stmt = stmt.where(key > position if after is not None else key < position)
    newest_first = limit is not None and after is None
    order = (MessageORM.created_at, MessageORM.id)
    stmt = stmt.order_by(*(c.desc() if newest_first else c.asc() for c in order)).limit(limit)
    rows = list((await session.scalars(stmt)).all())
    return rows[::-1] if newest_first else rows


@router.post("/{conversation_id}/ensure-folder", response_model=ConversationResponse)
async def ensure_conversation_folder(
    session: DbSession, user: ApprovedUser, conversation_id: UUID,
) -> ConversationResponse:
    """Tworzy (jeśli trzeba) katalog projektu powiązany z rozmową — pliki z Asystenta trafiają do „Moje materiały”."""
    c = await session.get(ConversationORM, conversation_id)
    if not c or c.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Rozmowa nie znaleziona")
    if c.project_id is not None:
        existing = await session.get(ProjectORM, c.project_id)
        if existing is not None and existing.user_id == user.id:
            return _conv_out(c)
        c.project_id = None
    base = (c.title or "").strip() or "Nowa rozmowa"
    name = base[:500]
    p = ProjectORM(
        id=uuid4(),
        user_id=user.id,
        name=name,
        description="Katalog powiązany z tą rozmową w Asystencie — pliki dodane z czatu trafiają tutaj.",
    )
    session.add(p)
    await session.flush()
    c.project_id = p.id
    c.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(c)
    return _conv_out(c)


@router.patch("/{conversation_id}", response_model=ConversationResponse)
async def patch_conversation(
    session: DbSession, user: ApprovedUser, conversation_id: UUID, body: ConversationPatch,
) -> ConversationResponse:
    c = await session.get(ConversationORM, conversation_id)
    if not c or c.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Rozmowa nie znaleziona")
    updates = body.model_dump(exclude_unset=True)
    if "title" in updates and updates["title"] is not None:
        t = str(updates["title"]).strip()
        if len(t) < 1:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Tytuł nie może być pusty")
        c.title = t
    if "project_id" in updates:
        pid = updates["project_id"]
        if pid is not None:
            p = await session.get(ProjectORM, pid)
            if not p or p.user_id != user.id:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Projekt nie znaleziony")
        c.project_id = pid
    c.updated_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(c)
    return _conv_out(c)


@router.delete("/{conversation_id}", response_model=None)
async def delete_conversation(
    session: DbSession, user: ApprovedUser, conversation_id: UUID,
) -> Response:
    c = await session.get(ConversationORM, conversation_id)
    if not c or c.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Rozmowa nie znaleziona")
    await session.delete(c)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
