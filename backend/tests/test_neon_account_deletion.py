"""Usunięcie konta (R3, RODO): login w Neon Auth musi zniknąć razem z kontem, bez cichych ponowień."""
from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from teacher_helper.adapters.http import routes_privacy
from teacher_helper.config import get_settings


@pytest.fixture
def neon_api(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("NEON_API_KEY", "test-api-key")
    monkeypatch.setenv("NEON_PROJECT_ID", "mute-lake-74354686")
    monkeypatch.setenv("NEON_BRANCH_ID", "br-pilot-1")
    get_settings.cache_clear()
    calls: list[httpx.Request] = []
    responses: list[httpx.Response] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return responses.pop(0)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        routes_privacy.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
    )
    yield calls, responses
    get_settings.cache_clear()


async def test_deletes_user_in_neon_auth_branch(neon_api) -> None:
    calls, responses = neon_api
    responses.append(httpx.Response(200, json={}))
    user_id = uuid4()

    await routes_privacy._delete_neon_identity(routes_privacy._neon_identity_delete_url(user_id))

    assert len(calls) == 1
    assert calls[0].method == "DELETE"
    assert str(calls[0].url) == (
        f"https://console.neon.tech/api/v2/projects/mute-lake-74354686/branches/br-pilot-1/auth/users/{user_id}"
    )
    assert calls[0].headers["Authorization"] == "Bearer test-api-key"


async def test_already_deleted_identity_counts_as_deleted(neon_api) -> None:
    calls, responses = neon_api
    responses.append(httpx.Response(404, json={"message": "not found"}))
    await routes_privacy._delete_neon_identity(routes_privacy._neon_identity_delete_url(uuid4()))
    assert len(calls) == 1


@pytest.mark.parametrize("status_code", [401, 403, 500, 503])
async def test_failed_identity_deletion_is_reported_once_without_retry(neon_api, status_code: int) -> None:
    calls, responses = neon_api
    responses.extend([httpx.Response(status_code), httpx.Response(200)])
    with pytest.raises(HTTPException) as exc:
        await routes_privacy._delete_neon_identity(routes_privacy._neon_identity_delete_url(uuid4()))
    assert exc.value.status_code == 502
    assert len(calls) == 1


@pytest.mark.parametrize("missing", ["NEON_API_KEY", "NEON_PROJECT_ID", "NEON_BRANCH_ID"])
def test_deletion_is_unavailable_without_neon_api_config(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    for name, value in {"NEON_API_KEY": "k", "NEON_PROJECT_ID": "p", "NEON_BRANCH_ID": "b"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(missing, "")
    get_settings.cache_clear()
    try:
        with pytest.raises(HTTPException) as exc:
            routes_privacy._neon_identity_delete_url(uuid4())
        assert exc.value.status_code == 503
    finally:
        get_settings.cache_clear()
