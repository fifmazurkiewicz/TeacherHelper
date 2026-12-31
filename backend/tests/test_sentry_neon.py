"""R7: awarie nowych integracji Neon trafiają do Sentry bez tokenów, kluczy i treści użytkownika."""
from __future__ import annotations

from collections.abc import Iterator
from uuid import uuid4

import boto3
import httpx
import pytest
import sentry_sdk
from botocore.stub import Stubber
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from teacher_helper.infrastructure.storage.neon import NeonStorage
from teacher_helper.monitoring import init_sentry

DSN = "https://0123456789abcdef0123456789abcdef@o1.ingest.de.sentry.io/123"
# Synthetic markers assembled at runtime so secret scanners do not mistake them for credentials.
API_KEY = "-".join(["napi", "synthetic", "marker", "9f8e7d"])
S3_SECRET = "-".join(["s3", "synthetic", "marker", "abc123"])
PRIVATE_KEY = "users/PRIVATE-teacher@example.com/lesson-plan.pdf"
USER_ID = str(uuid4())
TOKEN = "eyJhbGciOiJFZERTQSJ9.SYNTHETIC-TOKEN.signature"


class MemoryTransport(Transport):
    def __init__(self) -> None:
        super().__init__({"dsn": DSN})
        self.envelopes: list[Envelope] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryTransport]:
    old_client = sentry_sdk.get_client()
    monkeypatch.setenv("SENTRY_ENABLED", "true")
    monkeypatch.setenv("SENTRY_DSN", DSN)
    memory = MemoryTransport()
    assert init_sentry("teacherhelper-api", api=True, transport=memory)
    yield memory
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(old_client)


def _assert_private_data_absent(transport: MemoryTransport) -> None:
    assert len(transport.envelopes) == 1
    raw = transport.envelopes[0].serialize().decode()
    for secret in (API_KEY, S3_SECRET, PRIVATE_KEY, "teacher@example.com", USER_ID, TOKEN, "/Users/"):
        assert secret not in raw


def test_storage_failure_report_has_no_object_key_or_credentials(transport: MemoryTransport) -> None:
    client = boto3.client(
        "s3",
        endpoint_url="https://br-pilot.storage.c-1.eu-central-1.aws.neon.tech",
        region_name="eu-central-1",
        aws_access_key_id="AKIASYNTHETIC",
        aws_secret_access_key=S3_SECRET,
    )
    app = FastAPI()

    @app.get("/download")
    async def download() -> bytes:
        with Stubber(client) as stubber:
            stubber.add_client_error("get_object", service_error_code="AccessDenied", service_message=PRIVATE_KEY)
            return await NeonStorage(client=client).get(PRIVATE_KEY)

    with TestClient(app, raise_server_exceptions=False) as test_client:
        assert test_client.get("/download", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 500
    _assert_private_data_absent(transport)


def test_neon_api_failure_report_has_no_api_key_or_user_id(transport: MemoryTransport) -> None:
    app = FastAPI()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    @app.delete("/account")
    async def delete_account() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as client:
            await client.delete(
                f"https://console.neon.tech/api/v2/projects/p/branches/b/auth/users/{USER_ID}",
                headers={"Authorization": f"Bearer {API_KEY}"},
            )

    with TestClient(app, raise_server_exceptions=False) as test_client:
        assert test_client.delete("/account", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 500
    _assert_private_data_absent(transport)
