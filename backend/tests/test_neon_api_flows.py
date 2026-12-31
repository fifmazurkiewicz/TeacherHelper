"""Ścieżki HTTP 2.0.0 przez prawdziwą aplikację (R2, R3).

Fałszywe są tylko granice zewnętrzne: baza (sesja w pamięci), Neon Auth/API (httpx MockTransport)
i magazyn plików. Weryfikacja tokenów, bramka akceptacji i usuwanie konta działają naprawdę.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jwt.algorithms import OKPAlgorithm
from sqlalchemy.exc import IntegrityError

from teacher_helper.adapters.http import create_app, deps, routes_privacy
from teacher_helper.config import get_settings
from teacher_helper.infrastructure.db.models import UserORM, UserRole
from teacher_helper.security import erased_identities, neon_auth_jwt

AUTH_URL = "https://ep-flow-1.neonauth.eu-central-1.aws.neon.tech/neondb/auth"
ORIGIN = "https://ep-flow-1.neonauth.eu-central-1.aws.neon.tech"
NEON_API = "https://console.neon.tech/api/v2/projects/mute-lake-74354686/branches/br-pilot-1/auth"
CONFIRM = {"confirmation": "USUŃ MOJE KONTO"}

_REAL_ASYNC_CLIENT = httpx.AsyncClient


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)


@dataclass
class _File:
    name: str
    storage_key: str


class FakeDb:
    """Sesja w pamięci: zmiany widoczne dopiero po commit, rollback je odrzuca."""

    def __init__(self) -> None:
        self.users: dict[UUID, UserORM] = {}
        self.files: dict[UUID, list[_File]] = {}
        self.fail_delete_commit = False
        self.fail_delete_flush = False
        self._pending_add: list[UserORM] = []
        self._pending_delete: set[UUID] = set()

    async def get(self, _model: type, key: UUID) -> UserORM | None:
        if key in self._pending_delete:
            return None
        return self.users.get(key) or next((u for u in self._pending_add if u.id == key), None)

    def add(self, obj: UserORM) -> None:
        self._pending_add.append(obj)

    async def flush(self) -> None:
        if self.fail_delete_flush and self._pending_delete:
            raise IntegrityError("DELETE users", {}, Exception("constraint"))
        emails = {u.email for u in self.users.values()}
        for user in self._pending_add:
            if user.email in emails and user.id not in self.users:
                raise IntegrityError("INSERT users", {}, Exception("duplicate email"))

    async def commit(self) -> None:
        if self.fail_delete_commit and self._pending_delete:
            raise RuntimeError("database unavailable")
        await self.flush()
        for user in self._pending_add:
            self.users[user.id] = user
        for uid in self._pending_delete:
            self.users.pop(uid, None)
            self.files.pop(uid, None)
        self._pending_add.clear()
        self._pending_delete.clear()

    async def rollback(self) -> None:
        self._pending_add.clear()
        self._pending_delete.clear()

    async def refresh(self, _obj: Any) -> None:
        return None

    async def scalar(self, _stmt: Any) -> None:
        return None  # brak aktywnych zadań generacji

    async def scalars(self, stmt: Any) -> _Result:
        user_id = next(iter(stmt.compile().params.values()))
        return _Result(self.files.get(user_id, []))

    async def execute(self, stmt: Any) -> None:
        self._pending_delete.add(next(iter(stmt.compile().params.values())))


@dataclass
class FakeStorage:
    fail: bool = False
    deleted: list[str] = field(default_factory=list)

    async def delete(self, key: str) -> None:
        if self.fail:
            raise RuntimeError("storage down")
        self.deleted.append(key)


@dataclass
class Neon:
    signer: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    delete_status: int = 204
    delete_raises: bool = False
    branch_status: int = 200
    requests: list[httpx.Request] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"{AUTH_URL}/.well-known/jwks.json":
            jwk = OKPAlgorithm.to_jwk(self.signer.public_key(), as_dict=True)
            return httpx.Response(200, json={"keys": [{**jwk, "kid": "k1", "alg": "EdDSA"}]})
        self.requests.append(request)
        if request.method == "DELETE" and url.startswith(f"{NEON_API}/users/"):
            if self.delete_raises:
                raise httpx.ReadTimeout("timeout", request=request)
            return httpx.Response(self.delete_status, json={})
        if request.method == "GET" and url == NEON_API:
            return httpx.Response(self.branch_status, json={})
        return httpx.Response(599)

    def token(self, sub: UUID, email: str, **extra: Any) -> str:
        now = int(time.time())
        claims = {"sub": str(sub), "email": email, "emailVerified": True, "iss": ORIGIN, "aud": ORIGIN}
        claims |= {"iat": now, "exp": now + 900, **extra}
        return jwt.encode(claims, self.signer, algorithm="EdDSA", headers={"kid": "k1"})

    @property
    def deletes(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "DELETE"]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch):
    for name, value in {
        "NEON_AUTH_URL": AUTH_URL,
        "NEON_API_KEY": "test-api-key",
        "NEON_PROJECT_ID": "mute-lake-74354686",
        "NEON_BRANCH_ID": "br-pilot-1",
        "ADMIN_EMAILS": "admin@example.com",
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    neon_auth_jwt.reset_jwks_cache()
    erased_identities.reset_erased_identities_for_tests()

    neon = Neon()
    db = FakeDb()
    storage = FakeStorage()
    incidents: list[dict[str, Any]] = []

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: _REAL_ASYNC_CLIENT(transport=httpx.MockTransport(neon.handler), **kw)
    )
    monkeypatch.setattr(routes_privacy, "get_storage", lambda: storage)

    async def no_mail(_email: str) -> None:
        return None

    async def capture_incident(user_id: UUID, error_type: str) -> None:
        incidents.append({"user_id": user_id, "error_type": error_type})

    monkeypatch.setattr(deps, "notify_pending_account", no_mail)
    monkeypatch.setattr(routes_privacy, "_record_incomplete_erasure", capture_incident)

    app = create_app()

    async def session_override():
        yield db

    app.dependency_overrides[deps.get_db_session] = session_override
    client = _REAL_ASYNC_CLIENT(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")
    yield neon, db, storage, incidents, client
    get_settings.cache_clear()
    neon_auth_jwt.reset_jwks_cache()
    erased_identities.reset_erased_identities_for_tests()


def _approved_user(db: FakeDb, email: str = "teacher@example.com") -> UserORM:
    user = UserORM(
        id=uuid4(),
        email=email,
        hashed_password=None,
        role=UserRole.teacher,
        is_approved=True,
        created_at=datetime.now(timezone.utc),
    )
    db.users[user.id] = user
    return user


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- R2: dostęp tylko z poprawnym tokenem i po akceptacji -------------------------------------------


async def test_requests_without_valid_token_are_unauthorized(env) -> None:
    neon, _db, _storage, _incidents, client = env
    forged = Neon().token(uuid4(), "teacher@example.com")  # obcy klucz podpisu
    unverified = neon.token(uuid4(), "teacher@example.com", emailVerified=False)
    async with client:
        assert (await client.get("/v1/auth/me")).status_code == 401
        assert (await client.get("/v1/auth/me", headers=_auth(forged))).status_code == 401
        assert (await client.get("/v1/auth/me", headers=_auth(unverified))).status_code == 401


async def test_new_teacher_is_pending_until_admin_accepts(env) -> None:
    neon, db, _storage, _incidents, client = env
    sub = uuid4()
    token = neon.token(sub, "new@example.com")
    async with client:
        me = await client.get("/v1/auth/me", headers=_auth(token))
        assert me.status_code == 200
        assert me.json()["is_approved"] is False

        gated = await client.get("/v1/privacy/ai-disclosure", headers=_auth(token))
        assert gated.status_code == 403
        assert gated.json()["detail"]["code"] == "account_pending_approval"

        db.users[sub].is_approved = True
        assert (await client.get("/v1/privacy/ai-disclosure", headers=_auth(token))).status_code == 200


async def test_same_email_with_new_identity_gets_clear_conflict(env) -> None:
    neon, db, _storage, _incidents, client = env
    _approved_user(db, email="teacher@example.com")
    async with client:
        response = await client.get("/v1/auth/me", headers=_auth(neon.token(uuid4(), "teacher@example.com")))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "account_email_conflict"


async def test_missing_auth_configuration_is_reported_as_unavailable(env, monkeypatch: pytest.MonkeyPatch) -> None:
    neon, _db, _storage, _incidents, client = env
    token = neon.token(uuid4(), "teacher@example.com")
    monkeypatch.setenv("NEON_AUTH_URL", "")
    get_settings.cache_clear()
    async with client:
        assert (await client.get("/v1/auth/me", headers=_auth(token))).status_code == 503


# --- R3: usunięcie konta (RODO) -----------------------------------------------------------------------


async def test_account_deletion_erases_files_login_and_profile(env) -> None:
    neon, db, storage, _incidents, client = env
    user = _approved_user(db)
    db.files[user.id] = [_File("plan.pdf", "users/u/plan"), _File("song.mp3", "users/u/song")]
    token = neon.token(user.id, user.email)
    async with client:
        response = await client.request("DELETE", "/v1/privacy/account", headers=_auth(token), json=CONFIRM)
        assert response.status_code == 204
        assert storage.deleted == ["users/u/plan", "users/u/song"]
        assert [str(r.url) for r in neon.deletes] == [f"{NEON_API}/users/{user.id}"]
        assert neon.deletes[0].headers["Authorization"] == "Bearer test-api-key"
        assert user.id not in db.users

        # Token wydany przed usunięciem jest nadal ważny przez ~15 min: nie może odtworzyć profilu.
        again = await client.get("/v1/auth/me", headers=_auth(token))
    assert again.status_code == 401
    assert user.id not in db.users


@pytest.mark.parametrize("missing", ["NEON_API_KEY", "NEON_PROJECT_ID", "NEON_BRANCH_ID"])
async def test_deletion_without_neon_api_config_deletes_nothing(env, monkeypatch: pytest.MonkeyPatch, missing) -> None:
    neon, db, storage, _incidents, client = env
    user = _approved_user(db)
    db.files[user.id] = [_File("plan.pdf", "users/u/plan")]
    token = neon.token(user.id, user.email)
    monkeypatch.setenv(missing, "")
    get_settings.cache_clear()
    async with client:
        response = await client.request("DELETE", "/v1/privacy/account", headers=_auth(token), json=CONFIRM)
    assert response.status_code == 503
    assert storage.deleted == []
    assert neon.deletes == []
    assert user.id in db.users


async def test_account_deletion_also_erases_objects_still_queued_for_cleanup(env) -> None:
    neon, db, storage, _incidents, client = env
    user = _approved_user(db)
    db.files[f"u/{user.id}/%"] = [f"u/{user.id}/queued"]  # the fake resolves selects by their first parameter
    storage.fail = True
    headers = _auth(neon.token(user.id, user.email))
    async with client:
        assert (await client.request("DELETE", "/v1/privacy/account", headers=headers, json=CONFIRM)).status_code == 502
        assert neon.deletes == []
        storage.fail = False
        assert (await client.request("DELETE", "/v1/privacy/account", headers=headers, json=CONFIRM)).status_code == 204
    assert storage.deleted == [f"u/{user.id}/queued"]


async def test_file_storage_failure_keeps_login_and_profile(env) -> None:
    neon, db, storage, _incidents, client = env
    user = _approved_user(db)
    db.files[user.id] = [_File("plan.pdf", "users/u/plan")]
    storage.fail = True
    async with client:
        response = await client.request(
            "DELETE", "/v1/privacy/account", headers=_auth(neon.token(user.id, user.email)), json=CONFIRM
        )
    assert response.status_code == 502
    assert neon.deletes == []
    assert user.id in db.users


@pytest.mark.parametrize("neon_status", [401, 403, 500, 503])
async def test_neon_failure_keeps_profile_and_is_not_retried(env, neon_status: int) -> None:
    neon, db, _storage, _incidents, client = env
    user = _approved_user(db)
    neon.delete_status = neon_status
    token = neon.token(user.id, user.email)
    async with client:
        response = await client.request("DELETE", "/v1/privacy/account", headers=_auth(token), json=CONFIRM)
        assert response.status_code == 502
        assert len(neon.deletes) == 1
        assert user.id in db.users
        # Użytkownik może spróbować ponownie: nadal jest zalogowany i ma profil.
        assert (await client.get("/v1/auth/me", headers=_auth(token))).status_code == 200


async def test_neon_timeout_reports_unknown_state_and_keeps_profile(env) -> None:
    neon, db, _storage, _incidents, client = env
    user = _approved_user(db)
    neon.delete_raises = True
    async with client:
        response = await client.request(
            "DELETE", "/v1/privacy/account", headers=_auth(neon.token(user.id, user.email)), json=CONFIRM
        )
    assert response.status_code == 502
    assert "Nie wiadomo" in response.json()["detail"]
    assert len(neon.deletes) == 1
    assert user.id in db.users


async def test_identity_already_gone_on_existing_branch_completes_deletion(env) -> None:
    neon, db, _storage, _incidents, client = env
    user = _approved_user(db)
    neon.delete_status = 404
    async with client:
        response = await client.request(
            "DELETE", "/v1/privacy/account", headers=_auth(neon.token(user.id, user.email)), json=CONFIRM
        )
    assert response.status_code == 204
    assert user.id not in db.users


async def test_404_from_wrong_branch_is_not_treated_as_erasure(env) -> None:
    neon, db, _storage, _incidents, client = env
    user = _approved_user(db)
    neon.delete_status = 404
    neon.branch_status = 404
    async with client:
        response = await client.request(
            "DELETE", "/v1/privacy/account", headers=_auth(neon.token(user.id, user.email)), json=CONFIRM
        )
    assert response.status_code == 502
    assert len(neon.deletes) == 1
    assert user.id in db.users


async def test_profile_delete_rejected_by_database_keeps_login(env) -> None:
    neon, db, _storage, _incidents, client = env
    user = _approved_user(db)
    db.fail_delete_flush = True
    token = neon.token(user.id, user.email)
    async with client:
        response = await client.request("DELETE", "/v1/privacy/account", headers=_auth(token), json=CONFIRM)
        assert response.status_code == 500
        assert neon.deletes == []
        db.fail_delete_flush = False
        assert (await client.get("/v1/auth/me", headers=_auth(token))).status_code == 200


async def test_database_failure_after_login_deletion_is_flagged_for_admin(env) -> None:
    neon, db, _storage, incidents, client = env
    user = _approved_user(db)
    db.fail_delete_commit = True
    token = neon.token(user.id, user.email)
    async with client:
        response = await client.request("DELETE", "/v1/privacy/account", headers=_auth(token), json=CONFIRM)
        assert response.status_code == 500
        assert incidents == [{"user_id": user.id, "error_type": "RuntimeError"}]
        db.fail_delete_commit = False
        # Logowanie już nie istnieje: stary token nie może dalej używać ani odtworzyć konta.
        assert (await client.get("/v1/auth/me", headers=_auth(token))).status_code == 401
