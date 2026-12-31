"""Logowanie przez Neon Auth (R1, R2): tylko poprawny, zweryfikowany token Google daje dostęp."""
from __future__ import annotations

import time
from typing import Any
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from jwt.algorithms import OKPAlgorithm

from teacher_helper.adapters.http import deps
from teacher_helper.config import get_settings
from teacher_helper.infrastructure.db.models import UserORM, UserRole
from teacher_helper.security import neon_auth_jwt

AUTH_URL = "https://ep-test-123.neonauth.eu-central-1.aws.neon.tech/neondb/auth"
ORIGIN = "https://ep-test-123.neonauth.eu-central-1.aws.neon.tech"
JWKS_URL = f"{AUTH_URL}/.well-known/jwks.json"


class _Keys:
    def __init__(self) -> None:
        self.published: list[tuple[str, Ed25519PrivateKey]] = [("k1", Ed25519PrivateKey.generate())]
        self.outage = False
        self.jwks_requests = 0

    def jwks(self) -> dict[str, Any]:
        keys = []
        for kid, private in self.published:
            jwk = OKPAlgorithm.to_jwk(private.public_key(), as_dict=True)
            keys.append({**jwk, "kid": kid, "alg": "EdDSA", "use": "sig"})
        return {"keys": keys}


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> _Keys:
    monkeypatch.setenv("NEON_AUTH_URL", AUTH_URL)
    monkeypatch.setenv("ADMIN_EMAILS", "admin@example.com")
    get_settings.cache_clear()
    neon_auth_jwt.reset_jwks_cache()
    state = _Keys()

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == JWKS_URL
        state.jwks_requests += 1
        if state.outage:
            return httpx.Response(503)
        return httpx.Response(200, json=state.jwks())

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        neon_auth_jwt.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
    )
    yield state
    neon_auth_jwt.reset_jwks_cache()
    get_settings.cache_clear()


def _claims(**overrides: Any) -> dict[str, Any]:
    now = int(time.time())
    claims = {
        "sub": str(uuid4()),
        "email": "teacher@example.com",
        "emailVerified": True,
        "role": "authenticated",
        "iss": ORIGIN,
        "aud": ORIGIN,
        "iat": now,
        "exp": now + 900,
    }
    claims.update(overrides)
    return {k: v for k, v in claims.items() if v is not None}


def _token(private: Ed25519PrivateKey, claims: dict[str, Any], *, kid: str = "k1") -> str:
    return jwt.encode(claims, private, algorithm="EdDSA", headers={"kid": kid})


async def test_valid_google_token_is_accepted(keys: _Keys) -> None:
    claims = _claims()
    payload = await neon_auth_jwt.verify_neon_access_token(_token(keys.published[0][1], claims))
    assert payload is not None
    assert neon_auth_jwt.extract_user_id_from_payload(payload) == UUID(claims["sub"])


@pytest.mark.parametrize(
    "case",
    [
        "foreign_key",
        "other_project",
        "foreign_issuer",
        "foreign_audience",
        "expired",
        "email_not_verified",
        "email_verified_missing",
        "sub_not_uuid",
        "banned",
        "tampered",
        "garbage",
    ],
)
async def test_untrusted_tokens_are_rejected(keys: _Keys, case: str) -> None:
    own = keys.published[0][1]
    now = int(time.time())
    token = {
        "foreign_key": lambda: _token(Ed25519PrivateKey.generate(), _claims()),
        "other_project": lambda: _token(
            own, _claims(iss="https://ep-other.neonauth.aws.neon.tech", aud="https://ep-other.neonauth.aws.neon.tech")
        ),
        "foreign_issuer": lambda: _token(own, _claims(iss="https://attacker.example")),
        "foreign_audience": lambda: _token(own, _claims(aud="https://attacker.example")),
        "expired": lambda: _token(own, _claims(iat=now - 2000, exp=now - 1000)),
        "email_not_verified": lambda: _token(own, _claims(emailVerified=False)),
        "email_verified_missing": lambda: _token(own, _claims(emailVerified=None)),
        "sub_not_uuid": lambda: _token(own, _claims(sub="usr_123")),
        "banned": lambda: _token(own, _claims(banned=True)),
        "tampered": lambda: _token(own, _claims())[:-4] + "AAAA",
        "garbage": lambda: "not-a-jwt",
    }[case]()
    assert await neon_auth_jwt.verify_neon_access_token(token) is None


async def test_symmetric_or_unsigned_tokens_are_rejected(keys: _Keys) -> None:
    hs = jwt.encode(_claims(), "x" * 64, algorithm="HS256", headers={"kid": "k1"})
    unsigned = jwt.encode(_claims(), None, algorithm="none")
    assert await neon_auth_jwt.verify_neon_access_token(hs) is None
    assert await neon_auth_jwt.verify_neon_access_token(unsigned) is None


async def test_rotated_signing_key_is_picked_up(keys: _Keys) -> None:
    first = _token(keys.published[0][1], _claims())
    assert await neon_auth_jwt.verify_neon_access_token(first) is not None

    rotated = Ed25519PrivateKey.generate()
    keys.published.append(("k2", rotated))
    assert await neon_auth_jwt.verify_neon_access_token(_token(rotated, _claims(), kid="k2")) is not None


async def test_jwks_outage_denies_access(keys: _Keys) -> None:
    keys.outage = True
    assert await neon_auth_jwt.verify_neon_access_token(_token(keys.published[0][1], _claims())) is None


class _Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def time(self) -> float:
        return self.now


async def test_random_key_ids_cannot_flood_neon_with_jwks_requests(keys: _Keys) -> None:
    own = keys.published[0][1]
    assert await neon_auth_jwt.verify_neon_access_token(_token(own, _claims())) is not None
    for _ in range(10):
        assert await neon_auth_jwt.verify_neon_access_token(_token(own, _claims(), kid=str(uuid4()))) is None
    assert keys.jwks_requests <= 2


async def test_cached_keys_keep_users_signed_in_during_auth_outage(
    monkeypatch: pytest.MonkeyPatch, keys: _Keys
) -> None:
    clock = _Clock()
    monkeypatch.setattr(neon_auth_jwt, "time", clock)
    own = keys.published[0][1]
    assert await neon_auth_jwt.verify_neon_access_token(_token(own, _claims())) is not None

    keys.outage = True
    clock.now += 2 * 3600  # po TTL cache, Neon Auth nie odpowiada
    assert await neon_auth_jwt.verify_neon_access_token(_token(own, _claims())) is not None

    clock.now += 25 * 3600  # klucze zbyt stare, by im ufać
    assert await neon_auth_jwt.verify_neon_access_token(_token(own, _claims())) is None


async def test_small_clock_skew_between_neon_and_backend_is_tolerated(keys: _Keys) -> None:
    own = keys.published[0][1]
    now = int(time.time())
    assert await neon_auth_jwt.verify_neon_access_token(_token(own, _claims(iat=now + 10))) is not None
    assert await neon_auth_jwt.verify_neon_access_token(_token(own, _claims(iat=now - 900, exp=now - 10))) is not None
    assert await neon_auth_jwt.verify_neon_access_token(_token(own, _claims(iat=now - 900, exp=now - 120))) is None


class _FakeSession:
    """Minimalna sesja w pamięci zamiast Postgresa (granica zewnętrzna)."""

    def __init__(self) -> None:
        self.users: dict[UUID, UserORM] = {}

    async def get(self, _model: type, key: UUID) -> UserORM | None:
        return self.users.get(key)

    def add(self, user: UserORM) -> None:
        self.users[user.id] = user

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None


async def _current_user(session: _FakeSession, token: str) -> UserORM:
    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)
    return await deps.get_current_user(session, creds)  # type: ignore[arg-type]


async def test_new_teacher_waits_for_approval(monkeypatch: pytest.MonkeyPatch, keys: _Keys) -> None:
    notified: list[str] = []

    async def fake_notify(email: str) -> None:
        notified.append(email)

    monkeypatch.setattr(deps, "notify_pending_account", fake_notify)
    session = _FakeSession()
    claims = _claims(email="New.Teacher@example.com")

    user = await _current_user(session, _token(keys.published[0][1], claims))

    assert user.id == UUID(claims["sub"])
    assert user.email == "new.teacher@example.com"
    assert user.role == UserRole.teacher
    assert user.is_approved is False
    assert notified == ["new.teacher@example.com"]
    with pytest.raises(HTTPException) as exc:
        deps.require_approved_user(user)
    assert exc.value.status_code == 403
    assert exc.value.detail == deps.ACCOUNT_PENDING_APPROVAL


async def test_admin_email_is_approved_admin_on_first_login(monkeypatch: pytest.MonkeyPatch, keys: _Keys) -> None:
    async def fail_notify(email: str) -> None:
        raise AssertionError("approved admin must not trigger a pending-approval notification")

    monkeypatch.setattr(deps, "notify_pending_account", fail_notify)
    user = await _current_user(_FakeSession(), _token(keys.published[0][1], _claims(email="admin@example.com")))
    assert user.role == UserRole.admin
    assert deps.require_approved_user(user) is user


async def test_unverified_email_cannot_create_profile(keys: _Keys) -> None:
    session = _FakeSession()
    with pytest.raises(HTTPException) as exc:
        await _current_user(session, _token(keys.published[0][1], _claims(emailVerified=False)))
    assert exc.value.status_code == 401
    assert session.users == {}
