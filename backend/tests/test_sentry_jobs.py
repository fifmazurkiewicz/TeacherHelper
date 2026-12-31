"""Actual chat-job boundary keeps error persistence while monitoring fails safely."""

import json
import traceback
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from teacher_helper.adapters.http.schemas import ChatRequest
from teacher_helper.infrastructure import alert_webhook
from teacher_helper.infrastructure.llm_openrouter import OpenRouterLlmClient
from teacher_helper.use_cases import chat_job_runner
from teacher_helper.use_cases.error_reporting import set_error_reporter


@pytest.mark.parametrize("reporter_fails", [False, True])
async def test_chat_job_persists_failure_even_if_reporter_fails(monkeypatch, reporter_fails, caplog):
    user_id, job_id, conversation_id = uuid4(), uuid4(), uuid4()
    session = AsyncMock()
    session.get.return_value = SimpleNamespace(id=conversation_id, user_id=user_id, project_id=None)
    session.scalars.return_value = MagicMock(all=lambda: [])
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=session)
    context.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(chat_job_runner, "async_session_factory", lambda: context)
    monkeypatch.setattr(
        chat_job_runner,
        "get_job",
        AsyncMock(return_value=SimpleNamespace(user_id=user_id, conversation_id=conversation_id)),
    )
    monkeypatch.setattr(chat_job_runner, "claim_job_running", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_job_runner, "build_history_with_rolling_summary", AsyncMock(return_value=[]))
    private = "synthetic-private-provider-payload"
    alerts = []

    async def post(client, url, *, json, **kwargs):
        if url == "https://alert.invalid":
            alerts.append(json)
            return httpx.Response(500, text=private)
        return httpx.Response(503, text=private)

    async def execute(*args, **kwargs):
        if reporter_fails:
            raise RuntimeError(private)
        await OpenRouterLlmClient("fake", "fake").complete("system", "user")

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(
        alert_webhook, "get_settings", lambda: SimpleNamespace(alert_webhook_url="https://alert.invalid")
    )
    monkeypatch.setattr(chat_job_runner._orchestrator, "execute", execute)
    session.add = MagicMock()
    session.execute.return_value = SimpleNamespace(rowcount=1)
    observed = []

    def report(error):
        observed.append(error)
        if reporter_fails:
            raise OSError("monitoring offline")

    try:
        set_error_reporter(report)
        await chat_job_runner.run_chat_job(job_id, user_id, ChatRequest(message="synthetic"))
        [reported] = observed
        [alert] = alerts
        incident = json.loads(session.add.call_args.args[0].detail_json)
        stored = session.execute.await_args.args[0].compile().params["error"]
        assert stored == alert["message"] == "Nie udało się ukończyć zadania czatu."
        assert incident == {
            "code": "chat_job_failed" if reporter_fails else "provider_http",
            "status": None if reporter_fails else 503,
            "correlation_id": reported.correlation_id,
            "job_id": str(job_id),
        }
        assert incident.items() <= alert.items()
        assert reported.correlation_id in caplog.text
        assert private not in "".join(traceback.format_exception(reported)) + caplog.text + str(alert)
        assert session.commit.await_count == 2
    finally:
        set_error_reporter(None)
