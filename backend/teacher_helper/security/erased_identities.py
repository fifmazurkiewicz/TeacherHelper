"""Tożsamości usunięte w tym procesie: odrzucamy ich wciąż ważne tokeny (TTL Neon Auth 15 min).

Bez tego token wydany przed usunięciem konta odtworzyłby profil (RODO). Render Free = jeden proces,
więc pamięć procesu wystarcza; po restarcie ochrona znika, ale tokeny i tak wygasają po 15 min.
"""
from __future__ import annotations

import time
from uuid import UUID

# Dłużej niż czas życia tokenu (15 min) z zapasem na rozjazd zegarów.
ERASED_IDENTITY_TTL_SEC = 30 * 60

_erased: dict[UUID, float] = {}


def mark_identity_erased(user_id: UUID, *, now: float | None = None) -> None:
    current = time.time() if now is None else now
    _erased[user_id] = current + ERASED_IDENTITY_TTL_SEC
    for uid, expires_at in list(_erased.items()):
        if expires_at <= current:
            del _erased[uid]


def is_erased_identity(user_id: UUID, *, now: float | None = None) -> bool:
    expires_at = _erased.get(user_id)
    if expires_at is None:
        return False
    if expires_at <= (time.time() if now is None else now):
        del _erased[user_id]
        return False
    return True


def reset_erased_identities_for_tests() -> None:
    _erased.clear()
