"""Weryfikacja JWT Neon Auth (Managed Better Auth): JWKS, EdDSA (Ed25519)."""
from __future__ import annotations

import logging
import time
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
import jwt

from teacher_helper.config import get_settings

logger = logging.getLogger(__name__)

_ALGORITHMS = ["EdDSA"]
_JWKS_TTL_SEC = 3600

_jwks_cache: dict[str, Any] | None = None
_jwks_fetched_at: float = 0.0


def neon_auth_origin(auth_url: str) -> str:
    """Neon Auth ustawia `iss` i `aud` na origin adresu Auth (bez ścieżki)."""
    parts = urlsplit(auth_url.strip())
    if not parts.scheme or not parts.netloc:
        raise RuntimeError("NEON_AUTH_URL musi być pełnym adresem https://…")
    return f"{parts.scheme}://{parts.netloc}"


def _jwks_url() -> str:
    s = get_settings()
    if s.neon_auth_jwks_url:
        return s.neon_auth_jwks_url
    if not s.neon_auth_url:
        raise RuntimeError("Brak NEON_AUTH_URL — nie można zweryfikować tokenów")
    return f"{s.neon_auth_url.rstrip('/')}/.well-known/jwks.json"


async def _fetch_jwks(*, force: bool = False) -> dict[str, Any]:
    global _jwks_cache, _jwks_fetched_at
    now = time.time()
    if not force and _jwks_cache is not None and now - _jwks_fetched_at < _JWKS_TTL_SEC:
        return _jwks_cache
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(_jwks_url())
        resp.raise_for_status()
        _jwks_cache = resp.json()
        _jwks_fetched_at = now
        return _jwks_cache


def reset_jwks_cache() -> None:
    global _jwks_cache, _jwks_fetched_at
    _jwks_cache = None
    _jwks_fetched_at = 0.0


def _signing_key(jwks: dict[str, Any], kid: str | None) -> jwt.PyJWK | None:
    for key in jwt.PyJWKSet.from_dict(jwks).keys:
        if kid is None or key.key_id == kid:
            return key
    return None


async def verify_neon_access_token(token: str) -> dict[str, Any] | None:
    """Zwraca payload po pełnej weryfikacji albo None.

    Wymaga: podpisu EdDSA kluczem z JWKS, `iss` i `aud` równych originowi Neon Auth,
    ważnego `exp`, `sub` w formacie UUID oraz `emailVerified` == true (logowanie przez Google).
    """
    s = get_settings()
    if not s.neon_auth_url:
        raise RuntimeError("Brak NEON_AUTH_URL — nie można zweryfikować tokenów")
    origin = neon_auth_origin(s.neon_auth_url)
    try:
        header = jwt.get_unverified_header(token)
        if header.get("alg") not in _ALGORITHMS:
            return None
        kid = header.get("kid")
        key = _signing_key(await _fetch_jwks(), kid)
        if key is None:
            # Rotacja kluczy: jedno odświeżenie JWKS przed odrzuceniem.
            key = _signing_key(await _fetch_jwks(force=True), kid)
        if key is None:
            return None
        payload = jwt.decode(
            token,
            key,
            algorithms=_ALGORITHMS,
            audience=origin,
            issuer=origin,
            options={"require": ["exp", "iat", "sub", "iss", "aud"]},
        )
        UUID(str(payload["sub"]))
        if payload.get("emailVerified") is not True:
            return None
        if payload.get("banned") is True:
            return None
        return payload
    except (jwt.PyJWTError, ValueError, KeyError, httpx.HTTPError) as exc:
        logger.debug("Nieudana weryfikacja tokena Neon Auth: %s", type(exc).__name__)
        return None


def extract_user_id_from_payload(payload: dict[str, Any]) -> UUID:
    return UUID(str(payload["sub"]))
