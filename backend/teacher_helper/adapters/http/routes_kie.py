"""Authenticated KIE notifications. Only the provider record supplies audio URLs."""

from __future__ import annotations

import logging
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request

from teacher_helper.config import get_settings
from teacher_helper.infrastructure.db.models import FileAssetORM, FileCategory, FileStatus, KieOutputORM, KieTaskORM
from teacher_helper.infrastructure.db.session import async_session_factory
from teacher_helper.infrastructure.factories import build_music_generator
from teacher_helper.infrastructure.kie_webhook import verify_kie_webhook_signature
from teacher_helper.infrastructure.music_kie import download_audio_url
from teacher_helper.infrastructure.storage.factory import get_storage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/webhooks/kie", tags=["webhooks-kie"])
_storage = get_storage()


async def _save_vocal_separation(task_id: str) -> None:
    written: list[str] = []
    async with async_session_factory() as session:
        # Keep the claim until the pair commits. Rollback releases it for redelivery.
        task = await session.get(KieTaskORM, task_id, with_for_update=True)
        if task is None:
            # Delivery may race the commit of a successful submission.
            raise HTTPException(503, detail="Oczekiwanie na rejestrację zadania", headers={"Retry-After": "5"})
        if task.source_id is None or task.completed:
            return
        source = await session.get(FileAssetORM, task.source_id, with_for_update=True)
        if source is None or source.user_id != task.user_id:
            return
        generator = build_music_generator()
        if generator is None:
            raise RuntimeError("KIE unavailable")
        tracks = await generator.fetch_vocal_tracks(task_id)
        try:
            for label, url in tracks.items():
                audio = await download_audio_url(url)
                key = await _storage.put(audio, prefix=f"u/{task.user_id}")
                written.append(key)
                file_id = uuid4()
                session.add(
                    FileAssetORM(
                        id=file_id,
                        user_id=task.user_id,
                        project_id=source.project_id,
                        topic_id=source.topic_id,
                        parent_file_id=source.id,
                        name=f"{source.name.rsplit('.', 1)[0][:470]} — {label}.mp3",
                        category=FileCategory.music,
                        mime_type="audio/mpeg",
                        storage_key=key,
                        version=1,
                        size_bytes=len(audio),
                        status=FileStatus.draft,
                        extra={"module": "music", "source_file_id": str(source.id), "stem": label},
                    )
                )
                await session.flush()
                session.add(KieOutputORM(task_id=task_id, audio_id=label, file_id=file_id))
            task.completed = True
            if (source.extra or {}).get("kie_vocal_separation_task_id") == task_id:
                source.extra = {**source.extra, "kie_vocal_separation_status": "completed"}
            await session.flush()
        except BaseException:
            for key in written:
                try:
                    await _storage.delete(key)
                except Exception:
                    logger.warning("KIE storage cleanup failed")
            raise
        # A lost commit acknowledgement does not prove that the files are unreferenced.
        await session.commit()


@router.post("/music")
async def kie_music_callback(request: Request) -> dict:
    secret = (get_settings().kie_webhook_hmac_key or "").strip()
    if not secret:
        raise HTTPException(503, detail="Webhook KIE wyłączony")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, detail="Oczekiwano JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, detail="Oczekiwano obiektu JSON")
    data = body.get("data")
    data = data if isinstance(data, dict) else {}
    task_id = data.get("task_id") or data.get("taskId") or body.get("taskId")
    if not isinstance(task_id, str) or not verify_kie_webhook_signature(
        task_id, request.headers.get("x-webhook-timestamp"), request.headers.get("x-webhook-signature"), secret
    ):
        raise HTTPException(401, detail="Nieprawidłowy podpis webhooka")
    try:
        await _save_vocal_separation(task_id)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, detail="Nie udało się zapisać ścieżek audio") from None
    return {"code": 200, "msg": "ok"}
