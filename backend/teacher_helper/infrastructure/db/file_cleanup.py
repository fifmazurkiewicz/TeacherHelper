"""One durable intent per immutable object key. Never infer rollback from a commit error."""

import logging
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from teacher_helper.infrastructure.db.models import FileAssetORM, FileCleanupORM

logger = logging.getLogger(__name__)


async def stage_object(session: AsyncSession, storage, data: bytes, user_id: UUID) -> str:
    key = f"u/{user_id}/{uuid4().hex}"
    async with async_sessionmaker(session.bind).begin() as journal:
        journal.add(FileCleanupORM(storage_key=key, due_at=func.now() + timedelta(minutes=5)))

    # Hold the intent until the caller commits or rolls back. If a paused writer
    # lost its intent to cleanup it must never start the write.
    intent = await session.get(FileCleanupORM, key, with_for_update=True)
    if intent is None:
        raise RuntimeError("Upload expired")
    await storage.put_at(key, data)
    return key


async def queue_delete(session: AsyncSession, key: str) -> None:
    await session.execute(
        insert(FileCleanupORM)
        .values(storage_key=key)
        .on_conflict_do_update(index_elements=["storage_key"], set_={"due_at": func.now()})
    )


async def cleanup_objects(sessions: async_sessionmaker, storage, batch: int = 50) -> None:
    for _ in range(batch):
        async with sessions.begin() as session:
            intent = await session.scalar(
                select(FileCleanupORM)
                .where(FileCleanupORM.due_at <= func.now())
                .order_by(FileCleanupORM.due_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if intent is None:
                return
            # A fresh READ COMMITTED snapshot after locking sees committed uploads.
            live = await session.scalar(select(FileAssetORM.id).where(FileAssetORM.storage_key == intent.storage_key))
            if live is None:
                try:
                    await storage.delete(intent.storage_key)
                except Exception as exc:
                    logger.warning("Object cleanup deferred: %s", type(exc).__name__)
                    intent.due_at = func.now() + timedelta(minutes=1)
                    continue
            await session.delete(intent)
