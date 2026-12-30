"""Pliki w Neon Object Storage (R4): zapis, odczyt, usunięcie i krótkotrwały link do pobrania."""
from __future__ import annotations

import io
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from botocore.config import Config
from botocore.response import StreamingBody
from botocore.stub import ANY, Stubber

from teacher_helper.infrastructure.storage.neon import NeonStorage

ENDPOINT = "https://br-pilot.storage.c-1.eu-central-1.aws.neon.tech"


def _client():
    return boto3.client(
        "s3",
        endpoint_url=ENDPOINT,
        region_name="eu-central-1",
        aws_access_key_id="test-access-key",
        aws_secret_access_key="test-secret-key",
        config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"),
    )


@pytest.fixture
def storage():
    client = _client()
    with Stubber(client) as stubber:
        yield NeonStorage(client=client), stubber
        stubber.assert_no_pending_responses()


async def test_file_round_trip(storage) -> None:
    store, stubber = storage
    data = b"lesson plan"
    stubber.add_response(
        "put_object",
        {},
        {"Bucket": "teacherhelper", "Key": ANY, "Body": data, "ContentType": "application/pdf"},
    )
    key = await store.put(data, "users/u1/", content_type="application/pdf")
    assert key.startswith("users/u1/") and len(key) > len("users/u1/")

    stubber.add_response(
        "get_object",
        {"Body": StreamingBody(io.BytesIO(data), len(data))},
        {"Bucket": "teacherhelper", "Key": key},
    )
    assert await store.get(key) == data

    stubber.add_response("delete_object", {}, {"Bucket": "teacherhelper", "Key": key})
    await store.delete(key)


async def test_keys_are_unique_per_upload(storage) -> None:
    store, stubber = storage
    for _ in range(2):
        stubber.add_response("put_object", {}, {"Bucket": "teacherhelper", "Key": ANY, "Body": b"x", "ContentType": ANY})
    assert await store.put(b"x", "p") != await store.put(b"x", "p")


async def test_deleting_missing_file_is_not_an_error(storage) -> None:
    store, stubber = storage
    stubber.add_client_error("delete_object", service_error_code="NoSuchKey", http_status_code=404)
    await store.delete("gone")


async def test_storage_failure_on_delete_is_raised(storage) -> None:
    store, stubber = storage
    stubber.add_client_error("delete_object", service_error_code="AccessDenied", http_status_code=403)
    with pytest.raises(Exception, match="AccessDenied"):
        await store.delete("users/u1/file")


async def test_signed_url_is_path_style_signed_and_expires() -> None:
    url = await NeonStorage(client=_client()).signed_url("users/u1/song.mp3", expires_in=3600)
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    assert f"{parts.scheme}://{parts.netloc}" == ENDPOINT
    assert parts.path == "/teacherhelper/users/u1/song.mp3"
    assert query["X-Amz-Expires"] == ["3600"]
    assert query["X-Amz-Signature"][0]
    assert "test-secret-key" not in url


@pytest.mark.parametrize("seconds", [0, -1, 7 * 24 * 3600 + 1])
async def test_signed_url_lifetime_outside_neon_limits_is_refused(seconds: int) -> None:
    with pytest.raises(ValueError):
        await NeonStorage(client=_client()).signed_url("k", expires_in=seconds)


def test_missing_storage_credentials_fail_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    from teacher_helper.config import get_settings

    monkeypatch.setenv("NEON_STORAGE_ENDPOINT_URL", ENDPOINT)
    monkeypatch.setenv("NEON_STORAGE_ACCESS_KEY_ID", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="NEON_STORAGE"):
            NeonStorage()
    finally:
        get_settings.cache_clear()
