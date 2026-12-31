import asyncio
import base64
import hashlib
import hmac
import json
import time
from importlib import import_module

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI, HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from teacher_helper.adapters.http import routes_kie as webhook
from teacher_helper.adapters.http import routes_music_kie as music
from teacher_helper.adapters.http.schemas import KieMusicImportByTaskRequest
from teacher_helper.config import get_settings
from teacher_helper.infrastructure.db.file_cleanup import cleanup_objects
from teacher_helper.infrastructure.db.models import (
    Base,
    FileAssetORM,
    FileCleanupORM,
    KieOutputORM,
    KieTaskORM,
    UserORM,
)
from teacher_helper.infrastructure.kie_webhook import verify_kie_webhook_signature
from teacher_helper.infrastructure.music_kie import download_audio_url
from teacher_helper.infrastructure.rate_limit_db import RateLimitEventORM
from teacher_helper.use_cases.chat_orchestrator import ChatOrchestratorUseCase
from teacher_helper.use_cases.ports import MusicSubmitResult


def signature(ts, task="job"):
    return base64.b64encode(hmac.digest(b"fixture", f"{task}.{ts}".encode(), hashlib.sha256)).decode()


@pytest.mark.parametrize("offset,valid", [(-301, False), (-300, True), (300, True), (301, False)])
def test_signed_timestamp_window(monkeypatch, offset, valid):
    monkeypatch.setattr(time, "time", lambda: 1800000000)
    ts = str(1800000000 + offset)
    assert verify_kie_webhook_signature("job", ts, signature(ts), "fixture") is valid


@pytest.mark.parametrize(
    "url",
    [
        "http://cdn.test/a",
        "https://cdn.test.evil/a",
        "https://cdn.test@localhost/a",
        "https://localhost@cdn.test/a",
        "https://cdn.test:444/a",
        "https://127.0.0.1/a",
    ],
)
async def test_untrusted_destination(monkeypatch, url):

    monkeypatch.setattr(get_settings(), "kie_audio_hosts", "cdn.test")

    async def forbidden(*args, **kwargs):
        pytest.fail("unexpected network")

    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    with pytest.raises(ValueError):
        await download_audio_url(url)


class Store:
    def __init__(self):
        self.items = {}
        self.fail = False

    async def signed_url(self, *args, **kwargs):
        return "https://storage.test/source"

    async def put_at(self, key, data):
        if self.fail and self.items:
            raise OSError("interrupted")
        self.items[key] = data

    async def delete(self, key):
        del self.items[key]


def migrate(connection):
    tables = [t for t in Base.metadata.sorted_tables if t.name not in {"file_chunks", "kie_tasks", "kie_outputs"}]
    Base.metadata.create_all(connection, tables=tables)
    with Operations.context(MigrationContext.configure(connection)):
        import_module("migrations.versions.018_kie_tasks").upgrade()


@pytest.fixture
async def db(postgres, monkeypatch):
    engine = create_async_engine(postgres)
    async with engine.begin() as conn:
        await conn.run_sync(migrate)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(webhook, "async_session_factory", sessions)
    try:
        yield sessions
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


@pytest.fixture
def provider(monkeypatch):
    settings = get_settings()
    for name, value in dict(
        kie_audio_hosts="cdn.test",
        kie_api_base_url="https://kie.test",
        kie_api_key="fixture",
        kie_music_callback_url="https://app.test/callback",
        kie_webhook_hmac_key="fixture",
        require_resource_confirmation=False,
    ).items():
        monkeypatch.setattr(settings, name, value)
    requests = []
    store = Store()
    for route in [webhook, music]:
        monkeypatch.setattr(route, "_storage", store)

    async def respond(request):
        requests.append(request.url)
        if request.url.host == "cdn.test":
            if request.url.path == "/redirect":
                return httpx.Response(302, headers={"Location": "https://untrusted.test"})
            return httpx.Response(200, content=request.url.path.encode())
        assert request.url.host == "kie.test" and request.headers["authorization"] == "Bearer fixture"
        if request.method == "POST":
            data = {"taskId": "split"}
        elif request.url.path == "/api/v1/jobs/recordInfo":
            await asyncio.sleep(0.03)
            data = {
                "taskId": "split",
                "state": "success",
                "resultJson": json.dumps(
                    {"resultUrls": ["https://cdn.test/a_Vocals.mp3", "https://cdn.test/a_Instrumental.mp3"]}
                ),
            }
        else:
            data = {
                "taskId": "song",
                "status": "SUCCESS",
                "response": {"sunoData": [{"id": "one", "audioUrl": "https://cdn.test/song.mp3"}]},
            }
        return httpx.Response(200, json={"code": 200, "data": data})

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**{"transport": httpx.MockTransport(respond), **kw}))
    return store, requests


async def test_redirect(provider):
    with pytest.raises(httpx.HTTPStatusError):
        await download_audio_url("https://cdn.test/redirect")
    assert len(provider[1]) == 1


async def notify(task="split", bad=False):
    app = FastAPI()
    app.include_router(webhook.router)
    ts = str(int(time.time()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
        return await client.post(
            "/v1/webhooks/kie/music",
            headers={"x-webhook-timestamp": ts, "x-webhook-signature": signature(ts, "wrong" if bad else task)},
            json={"data": {"taskId": task, "vocal_removal_info": {"vocal_url": "https://cdn.test/forged"}}},
        )


async def test_auth_required(monkeypatch):
    monkeypatch.setattr(get_settings(), "kie_webhook_hmac_key", None)
    assert (await notify()).status_code == 503
    monkeypatch.setattr(get_settings(), "kie_webhook_hmac_key", "fixture")
    assert (await notify(bad=True)).status_code == 401


async def test_submission_survives_failed_poll_and_import_is_scoped(db, provider):
    class Pending:
        async def submit(self, request):
            return MusicSubmitResult(True, 200, {}, None, "song")

        async def fetch_task_record(self, task_id):
            raise TimeoutError

    store, requests = provider
    owner = UserORM(email="owner@example.test")
    other = UserORM(email="other@example.test")
    async with db() as session:
        session.add_all([owner, other])
        await session.commit()
        use_case = ChatOrchestratorUseCase(None, store, music_gen=Pending())
        with pytest.raises(TimeoutError):
            await use_case._handle_music(session, owner.id, None, "", {})

    async def save(user, task):
        async with db() as session:
            return await music.import_kie_music_by_task(session, user, KieMusicImportByTaskRequest(task_id=task))

    for user, task in [(owner, "unknown"), (other, "song")]:
        with pytest.raises(HTTPException) as exc:
            await save(user, task)
        assert exc.value.status_code == 404
    assert not requests
    a, b = await asyncio.gather(save(owner, "song"), save(owner, "song"))
    async with db() as session:
        assert len((await session.scalars(select(RateLimitEventORM))).all()) == 2
    assert a.id == b.id and a.user_id == owner.id and len(store.items) == 1


@pytest.mark.parametrize("interrupt", [False, True])
async def test_atomic_separation(db, provider, interrupt):
    store, requests = provider
    assert (await notify()).status_code == 503 and not requests
    async with db() as session:
        owner = UserORM(email="owner@example.test")
        session.add(owner)
        await session.flush()
        source = FileAssetORM(user_id=owner.id, storage_key="original", name="source.mp3", mime_type="audio/mpeg")
        session.add(source)
        await session.commit()
        await music.separate_vocals(session, owner, source.id)
    requests.clear()
    assert (await notify("unknown")).status_code == 503 and not requests
    if interrupt:
        store.fail = True
        assert (await notify()).status_code == 502
        async with db.begin() as session:
            await session.execute(update(FileCleanupORM).values(due_at=func.now()))
        await cleanup_objects(db, store)
        assert not store.items
        async with db() as session:
            assert not (await session.get(KieTaskORM, "split")).completed
            assert not (await session.scalars(select(KieOutputORM))).all()
        store.fail = False
        requests.clear()
    responses = await asyncio.gather(notify(), notify())
    assert all(r.status_code == 200 for r in responses)
    assert (await notify()).status_code == 200
    assert len(requests) == 3
    assert set(store.items.values()) == {b"/a_Vocals.mp3", b"/a_Instrumental.mp3"}
    async with db() as session:
        rows = (await session.scalars(select(FileAssetORM).where(FileAssetORM.parent_file_id == source.id))).all()
        assert len(rows) == 2 and all(r.user_id == owner.id for r in rows)
        assert (await session.get(KieTaskORM, "split")).completed


async def test_separation_waits_without_a_connection_and_rechecks_the_file(db, provider, monkeypatch):
    engine = db.kw["bind"]
    held = []
    async with db() as session:
        owner = UserORM(email="owner@example.test")
        session.add(owner)
        await session.flush()
        source = FileAssetORM(user_id=owner.id, storage_key="original", name="source.mp3", mime_type="audio/mpeg")
        session.add(source)
        await session.commit()
        source_id = source.id

    class Deleting:
        async def submit_vocal_separation(self, **kwargs):
            held.append(engine.pool.checkedout())
            async with db.begin() as other:
                await other.execute(delete(FileAssetORM).where(FileAssetORM.id == source_id))
            return MusicSubmitResult(True, 200, {}, None, "gone")

    monkeypatch.setattr(music, "build_music_generator", Deleting)
    async with db() as session:
        with pytest.raises(HTTPException) as exc:
            await music.separate_vocals(session, owner, source_id)
    assert exc.value.status_code == 404 and held == [0]
    async with db() as session:
        assert await session.get(KieTaskORM, "gone") is None


async def test_mismatched_record_never_downloads(provider):
    generator = webhook.build_music_generator()
    with pytest.raises(ValueError, match="invalid_vocal_record"):
        await generator.fetch_vocal_tracks("different")
    assert [url.host for url in provider[1]] == ["kie.test"]


async def test_disabled_callback_prevents_paid_separation(db, provider, monkeypatch):
    monkeypatch.setattr(get_settings(), "kie_webhook_hmac_key", None)
    async with db() as session:
        owner = UserORM(email="owner@example.test")
        session.add(owner)
        await session.flush()
        source = FileAssetORM(user_id=owner.id, storage_key="original", name="source.mp3", mime_type="audio/mpeg")
        session.add(source)
        await session.commit()
        with pytest.raises(HTTPException) as exc:
            await music.separate_vocals(session, owner, source.id)
        assert exc.value.status_code == 503
        assert not provider[1]


async def test_failed_accounting_keeps_accepted_task_private_and_reserved(db, provider):
    from sqlalchemy import text

    from teacher_helper.infrastructure.db.models import LlmBudgetReservationORM
    from teacher_helper.use_cases.budget import AccountingError

    async with db.begin() as session:
        owner = UserORM(email="owner@example.test")
        session.add(owner)
        await session.flush()
        source = FileAssetORM(user_id=owner.id, storage_key="original", name="source.mp3", mime_type="audio/mpeg")
        session.add(source)
        await session.execute(text("ALTER TABLE llm_usage_log ADD CONSTRAINT private_sentinel CHECK (false)"))

    async with db() as session:
        with pytest.raises(AccountingError) as failure:
            await music.separate_vocals(session, owner, source.id)
    assert "private_sentinel" not in str(failure.value)
    assert str(owner.id) not in str(failure.value)
    async with db() as session:
        task = await session.get(KieTaskORM, "split")
        assert (task.user_id, task.source_id) == (owner.id, source.id)
        assert await session.scalar(select(LlmBudgetReservationORM.user_id)) == owner.id


async def test_audio_stream_limit(monkeypatch):
    class Audio(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"abc"
            yield b"d"
            pytest.fail("read beyond audio limit")

    monkeypatch.setattr(get_settings(), "kie_audio_hosts", "cdn.test")
    client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=Audio()))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw))
    with pytest.raises(ValueError, match="audio_response_too_large"):
        await download_audio_url("https://cdn.test/audio", max_bytes=3)
