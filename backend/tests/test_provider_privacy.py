import traceback
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest

from teacher_helper.adapters.http.routes_jobs import get_job_status
from teacher_helper.infrastructure.jobs import STALE_RUNNING_JOB_MESSAGE
from teacher_helper.infrastructure.llm_openrouter import OpenRouterLlmClient

PRIVATE = "synthetic-private-provider-payload"


@pytest.mark.parametrize(
    ("response", "code", "status"),
    [
        (httpx.Response(429, text=PRIVATE), "provider_http", 429),
        (httpx.Response(200, json={PRIVATE: True}), "provider_invalid_response", 200),
        (
            httpx.Response(200, json={"choices": [{"finish_reason": "error", "error": PRIVATE}]}),
            "provider_invalid_response",
            200,
        ),
        (httpx.Response(200, text=PRIVATE), "provider_invalid_response", 200),
        (
            httpx.Response(200, json={"choices": [{"message": {}}], "usage": {"total_tokens": PRIVATE}}),
            "provider_invalid_response",
            200,
        ),
        (httpx.ReadTimeout(PRIVATE), "provider_timeout", None),
        (httpx.ConnectError(PRIVATE), "provider_transport", None),
    ],
)
async def test_openrouter_private_failure(monkeypatch, caplog, response, code, status):
    monkeypatch.setattr(httpx.AsyncClient, "post", AsyncMock(side_effect=[response]))
    with pytest.raises(RuntimeError) as caught:
        await OpenRouterLlmClient("fake", "fake").complete("system", "user")
    error = caught.value
    assert PRIVATE not in caplog.text + "".join(traceback.format_exception(error))
    assert error.code == code
    assert error.status == status
    assert UUID(error.correlation_id).version == 4


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (PRIVATE, "Nie udało się ukończyć zadania czatu."),
        (STALE_RUNNING_JOB_MESSAGE, STALE_RUNNING_JOB_MESSAGE),
    ],
)
async def test_poll_hides_legacy_errors(stored, expected):
    user = SimpleNamespace(id=uuid4())
    job = SimpleNamespace(
        id=uuid4(), user_id=user.id, status="error", kind="chat", conversation_id=uuid4(), error=stored
    )
    session = AsyncMock()
    session.get.return_value = job
    result = await get_job_status(session, user, job.id)
    assert result.error == expected
    assert PRIVATE not in result.model_dump_json()


async def test_http_diagnostics_do_not_log_private_metadata(caplog):
    import logging

    import teacher_helper.main  # noqa: F401 — apply API logging configuration

    caplog.set_level(logging.DEBUG)
    transport = httpx.MockTransport(lambda request: httpx.Response(503, extensions={"reason_phrase": PRIVATE.encode()}))
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.post(f"https://alert.invalid/{PRIVATE}")
    assert response.status_code == 503
    assert PRIVATE not in caplog.text
    assert not logging.getLogger("httpcore.http11").isEnabledFor(logging.DEBUG)


async def test_openrouter_success_keeps_tool_calls_and_usage(monkeypatch):
    message = {"content": "OK", "tool_calls": [{"id": "1", "function": {"name": "lookup", "arguments": "{}"}}]}
    response = httpx.Response(200, json={"choices": [{"message": message}], "usage": {"total_tokens": 11}})
    monkeypatch.setattr(httpx.AsyncClient, "post", AsyncMock(return_value=response))
    result = await OpenRouterLlmClient("fake", "fake").complete_with_tools("system", [], [])
    assert result.text == "OK"
    assert result.total_tokens == 11
    assert result.tool_calls[0].name == "lookup"
