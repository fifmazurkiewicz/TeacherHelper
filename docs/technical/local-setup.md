# Lokalne uruchomienie TeacherHelper

Architektura wersji 2.0.0 jest opisana w [ADR Neon](decisions/neon-2-0-0.md).
Domyślna ścieżka dev: **bez Dockera** — natywny Postgres + backend uv + frontend Vite.

## Wymagania

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- Node.js 20+ i npm
- Projekt Neon (2.0.0): gałąź bazy z **pgvector**, Neon Auth z Google i opcjonalnie Object Storage; lokalny Postgres z pgvector nadal działa jako baza, ale logowanie zawsze wymaga Neon Auth
- Pliki env: skopiuj `backend/.env.example` → `.env` w **korzeniu repo**; `frontend/.env.example` → `frontend/.env`

Pełna lista nazw zmiennych: [configuration.md](./configuration.md).

## 1. Baza danych

**Opcja A — lokalny Postgres**

1. Utwórz bazę `teacher`.
2. Włącz rozszerzenie: `CREATE EXTENSION IF NOT EXISTS vector;`
3. Ustaw w `.env` (korzeń repo): `DATABASE_URL`, `DATABASE_URL_SYNC` → `localhost:5432`.

**Opcja B — Neon (gałąź deweloperska)**

1. W konsoli Neon (gałąź deweloperska, np. `pilot`) skopiuj connection string z poolerem dla `DATABASE_URL` (`+asyncpg`) i bez poolera dla `DATABASE_URL_SYNC` (`+psycopg`, Alembic).
**Dla obu opcji**

1. Ustaw `NEON_AUTH_URL` (backend) i `VITE_NEON_AUTH_URL` (frontend). W Neon Auth dodaj zaufane domeny `http://127.0.0.1:18080` i `http://localhost:18080` i włącz Google (wspólna aplikacja deweloperska Neon). Wyłącz logowanie e-mailem i hasłem.
2. Dla plików w Neonie: `STORAGE_BACKEND=neon` i zmienne `NEON_STORAGE_*`; dla usuwania konta `NEON_API_KEY`, `NEON_PROJECT_ID`, `NEON_BRANCH_ID`.

Backend, CI i obraz Render korzystają z `backend/uv.lock`. Po zmianie zależności uruchom `uv lock` w katalogu `backend` i zapisz oba pliki w Git. Dodatek `sqlalchemy[asyncio]` zapewnia `greenlet` także na Apple Silicon.

## 2. Migracje

```bash
cd backend
uv sync --locked --python 3.11
uv run alembic upgrade head
```

Od 2.0.0 migracje nie tworzą konta admina; ustaw `ADMIN_EMAILS`, a admin pojawi się po pierwszym logowaniu Google.

## 3. Backend

```bash
cd backend
uv run uvicorn teacher_helper.main:app --host 127.0.0.1 --port 8080
```

Lokalnie zalecane:

- `STORAGE_BACKEND=local` (pliki w `backend/data/storage`)
- `VIDEO_GENERATION_ENABLED=false` (domyślnie)

## 4. Frontend

```bash
cd frontend
npm ci
npm run dev
```

Dev proxy: żądania `/th-api/*` → `BACKEND_INTERNAL_URL` (domyślnie `http://127.0.0.1:8080`).

## 5. Smoke test

| Krok | Oczekiwany wynik |
|---|---|
| `GET http://127.0.0.1:8080/api/health` | `200`, `{ "status": "ok", ... }` |
| `GET http://127.0.0.1:8080/api/health/ready` | `200` gdy DB działa |
| Frontend `http://127.0.0.1:18080` | strona logowania z przyciskiem Google |
| Logowanie Google (Neon Auth) | `GET /v1/auth/me` zwraca profil; nowe konto widzi ekran oczekiwania na akceptację |

## 6. Definition of Done (lokalnie)

```bash
cd backend && uv run ruff check .
cd backend && uv run pytest
cd frontend && npm run lint && npm run build
```

## Uwagi

- **Graft CLI** na Windows może być niesprawny — patrz `AGENTS.md`.
- **Redis / Qdrant** nie są wymagane po migracji (pgvector + rate limit w Postgresie).
- Sekrety API (OpenRouter, Tavily, KIE, ElevenLabs) — ustaw lokalnie w `.env`; nie commituj.

Testy KIE uruchom w katalogu backend poleceniem `uv run pytest tests/test_kie.py`. Testy integracyjne używają lokalnych `initdb` i `pg_ctl` z PATH, tymczasowego gniazda Unix i atrap HTTP oraz storage. Bez tych narzędzi pytest pomija przypadki bazodanowe. Konfigurację webhooka i listy `KIE_AUDIO_HOSTS` opisuje [konfiguracja](configuration.md#kie--generacja-i-separacja-wokalu).
