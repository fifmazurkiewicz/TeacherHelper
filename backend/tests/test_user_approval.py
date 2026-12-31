from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from teacher_helper.adapters.http import create_app
from teacher_helper.adapters.http.deps import (
    ACCOUNT_PENDING_APPROVAL,
    get_current_user,
    get_db_session,
    initial_is_approved_for_email,
    require_approved_user,
)
from teacher_helper.adapters.http.routes_admin import _admin_user_response, assert_can_set_approval
from teacher_helper.infrastructure.db.models import UserORM, UserRole


def _user(*, email: str = "t@example.com", role: UserRole = UserRole.teacher, approved: bool = False) -> UserORM:
    return UserORM(
        id=uuid4(),
        email=email,
        hashed_password="x",
        role=role,
        is_approved=approved,
        created_at=datetime.now(timezone.utc),
    )


def test_allowlist_email_is_approved_on_insert(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    from teacher_helper.config import get_settings

    get_settings.cache_clear()
    assert initial_is_approved_for_email("admin@example.com") is True
    assert initial_is_approved_for_email("teacher@example.com") is False
    get_settings.cache_clear()


def test_require_approved_rejects_pending_user() -> None:
    with pytest.raises(HTTPException) as exc:
        require_approved_user(_user(approved=False))
    assert exc.value.status_code == 403
    assert exc.value.detail == ACCOUNT_PENDING_APPROVAL


def test_require_approved_allows_accepted_user() -> None:
    user = _user(approved=True)
    assert require_approved_user(user) is user


def test_admin_response_includes_is_approved() -> None:
    pending = _admin_user_response(_user(approved=False))
    assert pending.is_approved is False
    accepted = _admin_user_response(_user(approved=True))
    assert accepted.is_approved is True


def test_admin_cannot_revoke_self() -> None:
    admin = _user(email="admin@example.com", role=UserRole.admin, approved=True)
    with pytest.raises(HTTPException) as exc:
        assert_can_set_approval(admin, admin, False)
    assert exc.value.status_code == 403


def test_admin_can_accept_other_user() -> None:
    admin = _user(email="admin@example.com", role=UserRole.admin, approved=True)
    target = _user(email="new@example.com", approved=False)
    assert_can_set_approval(admin, target, True)


async def _request_as(user: UserORM, method: str, path: str, **kwargs: object) -> httpx.Response:
    """Prawdziwa aplikacja i prawdziwa bramka; podmienione tylko uwierzytelnienie i baza."""
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db_session] = lambda: SimpleNamespace(refresh=AsyncMock())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def test_chat_route_requires_approval() -> None:
    response = await _request_as(_user(approved=False), "POST", "/v1/chat", json={"message": "hej"})
    assert response.status_code == 403
    assert response.json() == {"detail": ACCOUNT_PENDING_APPROVAL}


async def test_chat_route_lets_approved_user_past_the_gate() -> None:
    # Pusty body: 422 z walidacji dowodzi, że zaakceptowane konto nie dostaje 403.
    response = await _request_as(_user(approved=True), "POST", "/v1/chat", json={})
    assert response.status_code == 422


async def test_me_route_does_not_require_approval() -> None:
    user = _user(approved=False)
    response = await _request_as(user, "GET", "/v1/auth/me")
    assert response.status_code == 200
    assert response.json()["is_approved"] is False


async def test_requests_are_not_traced_through_global_otel_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    # Langfuse rejestruje globalnego providera; żądania HTTP nie mogą do niego trafiać.
    sink = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)

    response = await _request_as(_user(approved=False), "GET", "/v1/auth/me")

    assert response.status_code == 200
    assert sink.get_finished_spans() == ()
