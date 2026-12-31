"""Durable submission receipt and serialization shared by chat and manual import."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from teacher_helper.infrastructure.db.models import KieOutputORM, KieTaskORM


async def register_generation(session: AsyncSession, task_id: str, user_id: UUID) -> None:
    # A timeout or rollback of the chat turn must not discard the paid receipt.
    async with AsyncSession(session.bind) as receipt, receipt.begin():
        receipt.add(KieTaskORM(task_id=task_id, user_id=user_id))


async def lock_generation(session: AsyncSession, task_id: str, user_id: UUID) -> KieTaskORM | None:
    return await session.scalar(
        select(KieTaskORM)
        .where(KieTaskORM.task_id == task_id, KieTaskORM.user_id == user_id, KieTaskORM.source_id.is_(None))
        .with_for_update()
    )


async def existing_output(session: AsyncSession, task_id: str, audio_id: str) -> UUID | None:
    return await session.scalar(
        select(KieOutputORM.file_id).where(KieOutputORM.task_id == task_id, KieOutputORM.audio_id == audio_id)
    )
