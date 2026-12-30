from __future__ import annotations

from teacher_helper.config import get_settings
from teacher_helper.infrastructure.storage.local import LocalStorage
from teacher_helper.infrastructure.storage.neon import NeonStorage

_storage_instance: LocalStorage | NeonStorage | None = None


def get_storage() -> LocalStorage | NeonStorage:
    global _storage_instance
    if _storage_instance is None:
        backend = get_settings().storage_backend.lower().strip()
        if backend == "neon":
            _storage_instance = NeonStorage()
        else:
            _storage_instance = LocalStorage()
    return _storage_instance


def reset_storage_for_tests() -> None:
    global _storage_instance
    _storage_instance = None
