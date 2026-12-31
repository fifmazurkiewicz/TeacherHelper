"""Previews and downloads of library files (audit C6). Real app, local Postgres, local storage."""

import asyncio
from io import BytesIO
from uuid import uuid4

import boto3
from botocore.response import StreamingBody
from botocore.stub import Stubber
from PIL import Image
from test_file_safety import library  # noqa: F401  (fixture)

from teacher_helper.adapters.http import deps
from teacher_helper.infrastructure import thumbnails
from teacher_helper.infrastructure.db.models import FileAssetORM, FileCategory, FileStatus, UserORM
from teacher_helper.infrastructure.storage.neon import STREAM_CHUNK_BYTES, NeonStorage


def _png(width: int, height: int) -> bytes:
    out = BytesIO()
    Image.effect_noise((width, height), 90).convert("RGB").save(out, "PNG")
    return out.getvalue()


async def _add(sessions, storage, owner, data: bytes, name="photo.png", mime="image/png"):
    key = await storage.put(data)
    row = FileAssetORM(
        id=uuid4(), user_id=owner.id, name=name, category=FileCategory.other, mime_type=mime,
        storage_key=key, version=1, size_bytes=len(data), status=FileStatus.draft,
    )
    async with sessions.begin() as session:
        session.add(row)
    return row.id


def _count_reads(storage, monkeypatch) -> list[str]:
    reads: list[str] = []
    for method in ("get", "open"):
        real = getattr(storage, method)

        async def spy(key, _real=real):
            reads.append(key)
            return await _real(key)

        monkeypatch.setattr(storage, method, spy)
    return reads


async def test_preview_is_a_small_square_that_is_revalidated_without_reading_storage(library, monkeypatch):  # noqa: F811
    sessions, storage, user, client = library
    original = _png(1600, 900)
    file_id = await _add(sessions, storage, user, original)
    reads = _count_reads(storage, monkeypatch)

    first = await client.get(f"/v1/files/{file_id}/thumbnail")

    assert first.status_code == 200
    assert first.headers["content-type"] == "image/webp"
    assert first.headers["cache-control"] == "private, no-cache"
    assert Image.open(BytesIO(first.content)).size == (128, 128)
    assert len(first.content) < len(original) / 20

    again = await client.get(f"/v1/files/{file_id}/thumbnail", headers={"If-None-Match": first.headers["etag"]})

    assert again.status_code == 304 and not again.content
    assert len(reads) == 1


async def test_another_account_gets_neither_preview_nor_original(library, monkeypatch):  # noqa: F811
    sessions, storage, user, client = library
    file_id = await _add(sessions, storage, user, _png(300, 300))
    etag = (await client.get(f"/v1/files/{file_id}/thumbnail")).headers["etag"]
    async with sessions.begin() as session:
        other = UserORM(email="other@example.invalid", is_approved=True)
        session.add(other)
    client._transport.app.dependency_overrides[deps.require_approved] = lambda: other
    reads = _count_reads(storage, monkeypatch)

    # Same browser, new account: the cached validator must not unlock anything.
    preview = await client.get(f"/v1/files/{file_id}/thumbnail", headers={"If-None-Match": etag})
    original = await client.get(f"/v1/files/{file_id}/download")

    assert (preview.status_code, original.status_code) == (404, 404)
    assert reads == []


async def test_file_that_is_not_a_safe_image_has_no_preview(library, monkeypatch):  # noqa: F811
    sessions, storage, user, client = library
    broken = await _add(sessions, storage, user, b"not an image")
    svg = await _add(sessions, storage, user, b"<svg xmlns='http://www.w3.org/2000/svg'/>", "a.svg", "image/svg+xml")
    huge = await _add(sessions, storage, user, _png(200, 200))

    assert (await client.get(f"/v1/files/{broken}/thumbnail")).status_code == 415
    assert (await client.get(f"/v1/files/{svg}/thumbnail")).status_code == 415
    monkeypatch.setattr(thumbnails, "MAX_DECODED_PIXELS", 10_000)
    assert (await client.get(f"/v1/files/{huge}/thumbnail")).status_code == 415


async def test_a_full_list_of_previews_holds_at_most_two_originals_in_memory(library, monkeypatch):  # noqa: F811
    sessions, storage, user, client = library
    ids = [await _add(sessions, storage, user, _png(64, 64)) for _ in range(6)]
    real_get, active, peak = storage.get, 0, 0

    async def slow_get(key):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        try:
            return await real_get(key)
        finally:
            active -= 1

    monkeypatch.setattr(storage, "get", slow_get)

    responses = await asyncio.gather(*(client.get(f"/v1/files/{i}/thumbnail") for i in ids))

    assert [r.status_code for r in responses] == [200] * 6
    assert peak == 2


async def test_download_returns_the_whole_file_in_pieces(library, monkeypatch):  # noqa: F811
    sessions, storage, user, client = library
    data = bytes(range(256)) * 4096  # 1 MiB, several chunks
    file_id = await _add(sessions, storage, user, data, "Zajęcia.bin", "application/octet-stream")
    pieces: list[int] = []
    real_open = storage.open

    async def spy(key):
        size, chunks = await real_open(key)

        async def counted():
            async for chunk in chunks:
                pieces.append(len(chunk))
                yield chunk

        return size, counted()

    monkeypatch.setattr(storage, "open", spy)

    response = await client.get(f"/v1/files/{file_id}/download")

    assert response.status_code == 200
    assert response.content == data
    assert response.headers["content-length"] == str(len(data))
    assert "Zaj%C4%99cia.bin" in response.headers["content-disposition"]
    assert len(pieces) > 1 and max(pieces) <= 256 * 1024


async def test_object_storage_stream_reads_in_chunks_and_closes_the_body():
    client = boto3.client("s3", region_name="eu-central-1", aws_access_key_id="x", aws_secret_access_key="y")
    data = b"a" * (STREAM_CHUNK_BYTES + 10)
    raw = BytesIO(data)
    with Stubber(client) as stubber:
        stubber.add_response("get_object", {"Body": StreamingBody(raw, len(data)), "ContentLength": len(data)})
        size, chunks = await NeonStorage(client=client).open("k")
        received = [chunk async for chunk in chunks]

    assert size == len(data)
    assert [len(c) for c in received] == [STREAM_CHUNK_BYTES, 10]
    assert raw.closed
