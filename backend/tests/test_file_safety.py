"""Step 9 integration tests. Only disposable local Postgres and synthetic files."""

import asyncio
import io
import struct
import threading
import time
import zipfile
import zlib
from importlib import import_module
from uuid import uuid4

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from pypdf._codecs._codecs import LzwCodec
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from teacher_helper.adapters.http import deps, routes_files, routes_privacy, upload_limits
from teacher_helper.adapters.http.app import create_app
from teacher_helper.config import get_settings
from teacher_helper.infrastructure import text_extract
from teacher_helper.infrastructure.db.file_cleanup import cleanup_objects, stage_object
from teacher_helper.infrastructure.db.file_ops import purge_file_asset
from teacher_helper.infrastructure.db.models import (
    Base,
    ConversationORM,
    FileAssetORM,
    FileCleanupORM,
    MessageORM,
    ProjectORM,
    TopicORM,
    UserORM,
)
from teacher_helper.infrastructure.export import text_to_pdf
from teacher_helper.infrastructure.file_workers import run_file_work
from teacher_helper.infrastructure.rate_limit_db import RateLimitEventORM
from teacher_helper.infrastructure.storage.local import LocalStorage

TABLES = [
    m.__table__
    for m in (UserORM, ProjectORM, TopicORM, FileAssetORM, RateLimitEventORM, ConversationORM, MessageORM)
]


def migrate(conn):
    Base.metadata.create_all(conn, tables=TABLES)
    # Only the FK is needed for deleting chunks. No vector extension on CI.
    conn.execute(
        text(
            "CREATE TABLE file_chunks (id uuid PRIMARY KEY, file_asset_id uuid REFERENCES file_assets(id)"
            " ON DELETE CASCADE, chunk_index int, text text, embedding text)"
        )
    )
    with Operations.context(MigrationContext.configure(conn)):
        import_module("migrations.versions.020_file_cleanup").upgrade()


@pytest.fixture
async def library(postgres, tmp_path, monkeypatch):
    engine = create_async_engine(postgres)
    async with engine.begin() as conn:
        await conn.run_sync(migrate)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions.begin() as session:
        user = UserORM(email="owner@example.invalid", is_approved=True)
        session.add(user)
    storage = LocalStorage(tmp_path)
    monkeypatch.setattr(routes_files, "_storage", storage)
    app = create_app()

    async def db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[deps.get_db_session] = db
    app.dependency_overrides[deps.require_approved] = lambda: user
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield sessions, storage, user, client
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE file_chunks"))
            await conn.run_sync(Base.metadata.drop_all, tables=[FileCleanupORM.__table__, *TABLES])
        await engine.dispose()


@pytest.mark.parametrize("path", ["/v1/files", "/v1/voice/transcribe"])
@pytest.mark.parametrize("declared", [True, False])
async def test_multipart_limit_stops_input(path, declared, monkeypatch):
    monkeypatch.setattr(upload_limits, "MAX_FILE_BYTES", 10)
    monkeypatch.setattr(upload_limits, "MAX_AUDIO_BYTES", 10)
    headers = {"Content-Type": "multipart/form-data; boundary=blob"}
    if declared:
        headers["Content-Length"] = "999999"

    async def body():
        assert not declared
        yield b'--blob\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n'
        yield bytes(65536)
        pytest.fail("read past budget")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test") as client:
        assert (await client.post(path, headers=headers, content=body())).status_code == 413


async def due(sessions):
    async with sessions.begin() as session:
        await session.execute(update(FileCleanupORM).values(due_at=func.now()))


async def test_upload_boundary_and_committed_object_survives_cleanup(library, monkeypatch):
    sessions, storage, _, client = library
    monkeypatch.setattr(routes_files, "MAX_FILE_BYTES", 4)
    for size, status in [(5, 413), (4, 200)]:
        result = await client.post("/v1/files", files={"file": ("a.bin", bytes(size))})
        assert result.status_code == status
    await due(sessions)
    await cleanup_objects(sessions, storage)
    async with sessions() as db:
        row = (await db.scalars(select(FileAssetORM))).one()
        assert await storage.get(row.storage_key) == bytes(4)
        assert await db.scalar(select(FileCleanupORM)) is None


async def test_docx_expansion_rolls_back_and_reclaims_object(library, tmp_path):
    sessions, storage, _, client = library
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"x" * (8 * 1024**2 + 1))
    response = await client.post("/v1/files", files={"file": ("large.docx", data.getvalue())})
    assert response.status_code == 413
    await due(sessions)
    await cleanup_objects(sessions, storage)
    assert not any(p.is_file() for p in tmp_path.rglob("*"))
    async with sessions() as db:
        assert await db.scalar(select(FileAssetORM)) is None


async def test_cleanup_skips_uncommitted_upload(library, monkeypatch):
    sessions, storage, user, _ = library
    from datetime import timedelta

    import teacher_helper.infrastructure.db.file_cleanup as cleanup

    monkeypatch.setattr(cleanup, "timedelta", lambda **kw: timedelta(0))
    async with sessions() as db:
        key = await stage_object(db, storage, b"pending", user.id)
        await asyncio.wait_for(cleanup_objects(sessions, storage), 2)
        assert await storage.get(key) == b"pending"
        await db.rollback()
    await cleanup_objects(sessions, storage)
    with pytest.raises(FileNotFoundError):
        await storage.get(key)


async def test_delete_rollback_retry_and_missing_object(library):
    sessions, storage, user, _ = library
    key = await storage.put(b"keep")
    async with sessions.begin() as db:
        db.add(FileAssetORM(id=uuid4(), user_id=user.id, name="a", storage_key=key))
    for commit in (False, True):
        async with sessions() as db:
            await purge_file_asset(db, await db.scalar(select(FileAssetORM)))
            assert await storage.get(key) == b"keep"
            if commit:
                await db.commit()
            else:
                await db.rollback()
                await cleanup_objects(sessions, storage)
                assert await storage.get(key) == b"keep"

    class LostAck:
        async def delete(self, key):
            await storage.delete(key)
            raise TimeoutError

    await cleanup_objects(sessions, LostAck())
    async with sessions() as db:
        assert await db.scalar(select(FileAssetORM)) is None
        assert await db.get(FileCleanupORM, key)
    with pytest.raises(FileNotFoundError):
        await storage.get(key)
    await due(sessions)
    await cleanup_objects(sessions, storage)
    async with sessions() as db:
        assert await db.get(FileCleanupORM, key) is None


async def test_file_workers_allow_polling_and_bound_parallelism():
    gate = threading.Event()
    entered = []

    def slow():
        entered.append(threading.get_ident())
        gate.wait(2)

    tasks = [asyncio.create_task(run_file_work(slow)) for _ in range(5)]
    try:
        start = time.monotonic()
        while len(entered) < 2 and time.monotonic() - start < 1:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.03)
        assert len(entered) == 2 and not any(t.done() for t in tasks)
    finally:
        gate.set()
        await asyncio.gather(*tasks)


async def test_parallel_cleanup_deletes_each_object_once(library):
    sessions, storage, _, _ = library
    keys = sorted([await storage.put(b"orphan") for _ in range(6)])
    async with sessions.begin() as db:
        db.add_all(FileCleanupORM(storage_key=key) for key in keys)
    deleted = []

    class Slow:
        async def delete(self, key):
            deleted.append(key)
            await asyncio.sleep(0.02)
            await storage.delete(key)

    await asyncio.wait_for(asyncio.gather(cleanup_objects(sessions, Slow()), cleanup_objects(sessions, Slow())), 5)
    assert sorted(deleted) == keys
    async with sessions() as db:
        assert await db.scalar(select(FileCleanupORM)) is None


async def test_delete_committing_during_cleanup_of_the_upload_intent_is_not_lost(library):
    """Cleanup holds the upload intent while the owner deletes the same file."""
    sessions, storage, user, _ = library
    key = await storage.put(b"gone")
    async with sessions.begin() as db:
        db.add(FileAssetORM(id=uuid4(), user_id=user.id, name="a", storage_key=key))
        db.add(FileCleanupORM(storage_key=key))

    async with sessions.begin() as cleaner:
        intent = await cleaner.get(FileCleanupORM, key, with_for_update=True)

        async def delete_file():
            async with sessions.begin() as db:
                await purge_file_asset(db, await db.scalar(select(FileAssetORM)))

        deletion = asyncio.create_task(delete_file())
        await asyncio.sleep(0.2)
        assert not deletion.done()
        await cleaner.delete(intent)  # it saw the asset as still live
    await asyncio.wait_for(deletion, 5)
    await cleanup_objects(sessions, storage)
    with pytest.raises(FileNotFoundError):
        await storage.get(key)


async def test_failed_chat_turn_reclaims_generated_object(library, monkeypatch, tmp_path):
    sessions, storage, user, _ = library
    from teacher_helper.use_cases import chat_orchestrator

    async def no_index(*args):
        pass

    monkeypatch.setattr(chat_orchestrator, "index_file_content", no_index)
    chat = chat_orchestrator.ChatOrchestratorUseCase(None, storage)
    async with sessions() as db:
        await chat._persist_file(db, user.id, None, "poetry", data=b"x", mime="text/plain", ext="txt", extra={})
        await db.rollback()
    await due(sessions)
    await cleanup_objects(sessions, storage)
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


async def test_delete_all_materials_keeps_objects_until_commit(library, monkeypatch):
    sessions, storage, user, client = library
    key = await storage.put(b"mine")
    async with sessions.begin() as db:
        other = UserORM(email="other@example.invalid", is_approved=True)
        db.add(other)
        await db.flush()
        foreign = await storage.put(b"theirs")
        db.add(FileAssetORM(user_id=user.id, name="a", storage_key=key))
        db.add(FileAssetORM(user_id=other.id, name="b", storage_key=foreign))

    async def idle(*args):
        pass

    monkeypatch.setattr(routes_privacy, "_ensure_no_active_generation", idle)
    body = {"confirmation": routes_privacy.DELETE_MATERIALS_CONFIRMATION}
    with monkeypatch.context() as broken:

        async def lost(self):
            raise OSError("commit failed")

        broken.setattr(AsyncSession, "commit", lost)
        with pytest.raises(OSError):
            await client.request("DELETE", "/v1/privacy/materials", json=body)
    await cleanup_objects(sessions, storage)
    assert await storage.get(key) == b"mine"

    assert (await client.request("DELETE", "/v1/privacy/materials", json=body)).status_code == 204
    await cleanup_objects(sessions, storage)
    with pytest.raises(FileNotFoundError):
        await storage.get(key)
    assert await storage.get(foreign) == b"theirs"


@pytest.mark.parametrize("name", ["bomb.pptx", "bomb.docx"])
async def test_office_package_total_expansion_is_rejected(library, monkeypatch, name):
    _, _, _, client = library
    monkeypatch.setattr(text_extract, "MAX_PACKAGE_BYTES", 1000)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("ppt/media/a.bin", bytes(1001))
    response = await client.post("/v1/files", files={"file": (name, data.getvalue())})
    assert response.status_code == 413


@pytest.mark.parametrize("part,forged", [("word/document.bin", None), ("word/media/a.png", None), ("a.xml", 100)])
def test_office_limit_ignores_names_and_declared_sizes(part, forged):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(part, b"<a>" + b" " * text_extract.MAX_XML_BYTES)
    raw = bytearray(data.getvalue())
    if forged:
        struct.pack_into("<I", raw, raw.index(b"PK\x01\x02") + 24, forged)
    with pytest.raises(text_extract.DocumentTooLarge):
        text_extract.check_office_package(bytes(raw))


def pdf_with_content(content: bytes) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject("/Contents")] = writer._add_object(stream.flate_encode())
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


async def test_pdf_stream_bomb_is_rejected_and_normal_pdf_still_reads(library, monkeypatch):
    _, _, _, client = library
    good = text_to_pdf("Zwykla lekcja")
    assert "Zwykla lekcja" in text_extract.extract_plain_text(good, "application/pdf", "a.pdf")
    monkeypatch.setattr(text_extract, "MAX_PDF_STREAM_BYTES", 64 * 1024)
    response = await client.post("/v1/files", files={"file": ("bomb.pdf", pdf_with_content(b" " * 100_000))})
    assert response.status_code == 413


async def test_malformed_multipart_is_a_client_error(library):
    *_, client = library
    headers = {"Content-Type": "multipart/form-data; boundary=blob"}
    assert (await client.post("/v1/files", headers=headers, content=b"garbage")).status_code == 400


async def test_interrupted_write_leaves_a_recoverable_intent_even_if_caller_commits(library, tmp_path):
    sessions, storage, user, _ = library

    class PartialWrite:
        async def put_at(self, key, data):
            await storage.put_at(key, data)
            raise TimeoutError

    async with sessions() as db:
        with pytest.raises(TimeoutError):
            await stage_object(db, PartialWrite(), b"half", user.id)
        await db.commit()
    await due(sessions)
    await cleanup_objects(sessions, storage)
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


async def test_project_deletion_removes_objects_after_commit(library, monkeypatch):
    sessions, storage, user, client = library
    key = await storage.put(b"project")
    async with sessions.begin() as db:
        project = ProjectORM(id=uuid4(), user_id=user.id, name="p")
        db.add(project)
        await db.flush()
        db.add(FileAssetORM(user_id=user.id, project_id=project.id, name="a", storage_key=key))
    monkeypatch.setattr(get_settings(), "require_resource_confirmation", False)
    assert (await client.delete(f"/v1/projects/{project.id}")).status_code == 204
    assert await storage.get(key) == b"project"
    await cleanup_objects(sessions, storage)
    with pytest.raises(FileNotFoundError):
        await storage.get(key)


def pdf_with_pages(filter_name: str, encoded: bytes, pages: int = 1) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import EncodedStreamObject, NameObject

    writer = PdfWriter()
    for _ in range(pages):
        stream = EncodedStreamObject()
        stream._data = encoded
        stream[NameObject("/Filter")] = NameObject(filter_name)
        writer.add_blank_page(width=100, height=100)[NameObject("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize(
    "filter_name,encoded,pages",
    [
        # Wrong adler32: zlib refuses it, pypdf's recovery still returns every byte.
        ("/FlateDecode", zlib.compress(b" " * 40_000)[:-4] + b"bad!", 4),
        ("/LZWDecode", LzwCodec().encode(b" " * 100_000), 1),
        ("/RunLengthDecode", b"\x81 " * 1000 + b"\x80", 1),
        ("/ASCII85Decode", b"z" * 20_000 + b"~>", 1),
    ],
    ids=["damaged-flate-total", "lzw", "run-length", "ascii85"],
)
def test_pdf_expansion_budget_covers_every_decoder(monkeypatch, filter_name, encoded, pages):
    data = pdf_with_pages(filter_name, encoded, pages)
    monkeypatch.setattr(text_extract, "MAX_PDF_STREAM_BYTES", 64 * 1024)
    monkeypatch.setattr(text_extract, "MAX_PDF_TOTAL_BYTES", 100 * 1024)
    with pytest.raises(text_extract.DocumentTooLarge):
        text_extract.extract_plain_text(data, "application/pdf", "a.pdf")


@pytest.mark.parametrize(
    "filter_name,encoded",
    [
        ("/LZWDecode", LzwCodec().encode(b"BT (abababab lesson) Tj ET")),
        ("/RunLengthDecode", bytes([25]) + b"BT (abababab lesson) Tj ET" + b"\x80"),
    ],
)
def test_legitimate_legacy_filters_still_extract(filter_name, encoded):
    text = text_extract.extract_plain_text(pdf_with_pages(filter_name, encoded), "application/pdf", "a.pdf")
    assert "abababab lesson" in text
