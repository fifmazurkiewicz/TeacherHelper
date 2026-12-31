# Konfiguracja — zmienne środowiskowe

Architektura wersji 2.0.0 jest opisana w [ADR Neon](decisions/neon-2-0-0.md).
**Tylko nazwy** — wartości ustaw lokalnie w `.env` / Vercel / Render. Szablony: `backend/.env.example`, `frontend/.env.example`.

Plik `.env` backendu wczytywany jest z **korzenia repozytorium** (nie z `backend/`).

## 2.0.0 — Neon

Twarda wymiana Supabase na Neon. Wartości ustawia właściciel lokalnie; w repozytorium są tylko nazwy.

### Backend — dodane

| Zmienna | Opis |
|---|---|
| `NEON_AUTH_URL` | Adres Neon Auth (publiczny); `iss`/`aud` tokenów = jego origin |
| `NEON_AUTH_JWKS_URL` | Opcjonalnie; domyślnie `{NEON_AUTH_URL}/.well-known/jwks.json` |
| `NEON_API_KEY` | Sekret, tylko backend: usuwanie użytkownika Neon Auth przy usunięciu konta |
| `NEON_PROJECT_ID`, `NEON_BRANCH_ID` | Projekt i gałąź z użytkownikami Neon Auth |
| `NEON_API_BASE_URL` | Opcjonalnie; domyślnie `https://console.neon.tech/api/v2` |
| `STORAGE_BACKEND` | `local` (dev) lub `neon` |
| `NEON_STORAGE_ENDPOINT_URL` | Endpoint S3 gałęzi (path-style) |
| `NEON_STORAGE_REGION` | Domyślnie `eu-central-1` |
| `NEON_STORAGE_BUCKET` | Domyślnie `teacherhelper` |
| `NEON_STORAGE_ACCESS_KEY_ID`, `NEON_STORAGE_SECRET_ACCESS_KEY` | Poświadczenie S3 (sekret) z zakresem `storage:read`/`storage:write` |

### Frontend — dodane

| Zmienna | Opis |
|---|---|
| `VITE_NEON_AUTH_URL` | Adres Neon Auth (publiczny) |

### Połączenia z bazą

`DATABASE_URL` (pooler, `+asyncpg`) i `DATABASE_URL_SYNC` (połączenie bezpośrednie, `+psycopg`, Alembic) muszą wskazywać tę samą bazę. Na Render używaj gałęzi `production`, lokalnie osobnej gałęzi lub lokalnego Postgresa.

### Usunięte w 2.0.0

`SUPABASE_URL`, `SUPABASE_JWKS_URL`, `SUPABASE_JWT_AUDIENCE`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET`, `STORAGE_BACKEND=supabase`, `JWT_EXPIRE_HOURS`, `ADMIN_SEED_EMAIL`, `ADMIN_SEED_PASSWORD`, `ADMIN_SEED_DISPLAY_NAME`, `SKIP_ADMIN_SEED` (seed nic nie robi), `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`. `JWT_SECRET` i `JWT_ALGORITHM` zostają wyłącznie do tokenów potwierdzeń zasobów.

## Historia: migracja na standard (2026-08, Supabase — zastąpione przez 2.0.0)

#### ADDED (migracja na standard)

#### Backend

| Zmienna | Opis |
|---|---|
| `SUPABASE_URL` | URL projektu Supabase |
| `SUPABASE_JWKS_URL` | JWKS do weryfikacji JWT (backend) |
| `SUPABASE_PROJECT_REF` | Ref projektu Supabase |
| `SUPABASE_SERVICE_ROLE_KEY` | Klucz service role (tylko backend, Storage) |
| `SUPABASE_STORAGE_BUCKET` | Nazwa bucketu Storage |
| `STORAGE_BACKEND` | `local` (dev) lub `supabase` (prod) |
| `RETENTION_CLEANUP_INTERVAL_HOURS` | Co ile godzin backend usuwa przeterminowane dane operacyjne; domyślnie `24` |
| `GENERATION_JOB_RETENTION_DAYS` | Zakończone zadania generacji; domyślnie `90` dni |
| `LLM_USAGE_RETENTION_DAYS` | Logi rozliczeń modeli; domyślnie `730` dni |
| `SYSTEM_INCIDENT_RETENTION_DAYS` | Incydenty operacyjne; domyślnie `365` dni |
| `VIDEO_GENERATION_ENABLED` | `true` / `false` — flaga Veo |
| `SKIP_ADMIN_SEED` | `1` na produkcji — pomija seed admina |
| `ADMIN_EMAILS` | Puste = bez auto-przypisania; np. `fifmazurkiewicz@gmail.com` — tylko te e-maile są adminem (Supabase Auth) |

#### Frontend (prefiks `VITE_`)

| Zmienna | Opis |
|---|---|
| `VITE_SUPABASE_URL` | URL projektu Supabase |
| `VITE_SUPABASE_ANON_KEY` | Klucz anon (publiczny) |
| `VITE_API_URL` | Pełny URL API (prod); w dev opcjonalnie — domyślnie proxy `/th-api` |

### REMOVED

| Zmienna | Powód |
|---|---|
| `QDRANT_URL` | pgvector w Postgresie |
| `QDRANT_API_KEY` | j.w. |
| `QDRANT_COLLECTION` | j.w. |
| `REDIS_URL` | rate limit w Postgresie |
| `JWT_SECRET` | Supabase Auth |
| `JWT_ALGORITHM` | j.w. |
| `JWT_EXPIRE_HOURS` | j.w. |

### MODIFIED

| Zmienna | Lokalnie | Produkcja |
|---|---|---|
| `DATABASE_URL` | `localhost:5432` (async) | Supavisor pooler (async) |
| `DATABASE_URL_SYNC` | `localhost:5432` (sync, Alembic) | Supavisor pooler (sync) |
| `CORS_ORIGINS` | `http://localhost:5173`, `127.0.0.1:*` | Vercel + `teacherhelper.fmazurkiewicz.dev` |

## Bez zmian (wybrane, nadal używane)

Backend (korzeń `.env`): `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`, `OPENROUTER_MODULE_MODEL`, `OPENROUTER_IMAGE_MODEL`, `OPENAI_API_KEY`, `EMBEDDINGS_BACKEND`, `EMBEDDING_DIM`, `WEB_SEARCH_ENABLED` (domyślnie `false`), `TAVILY_API_KEY`, `KIE_API_KEY`, `ELEVENLABS_API_KEY`, `XAI_API_KEY`, `ADMIN_API_KEY`, `CORS_ORIGINS`, `DEFAULT_RATE_LIMIT_RPM`, limity LLM (`LLM_DAILY_*`, `DEFAULT_USER_LLM_DAILY_TOKEN_LIMIT`), chat context (`CHAT_*`), opcjonalnie Langfuse / alerty.

Frontend (`frontend/.env`): `BACKEND_INTERNAL_URL`. Panel admina w SPA: rola admin w profilu aplikacji (bez `VITE_ADMIN_API_KEY`).

## Platformy

| Platforma | Gdzie ustawić |
|---|---|
| Render (backend) | Dashboard → Environment — wszystkie backendowe + `DATABASE_URL` przez pooler |
| Vercel (frontend) | `VITE_*` + ewentualnie build env |
| Neon (2.0.0) | Gałąź bazy, Neon Auth (Google, zaufane domeny, e-mail+hasło wyłączone), bucket, poświadczenia S3, klucz API |

[Plan przełączenia na Neon](../superpowers/plans/2026-12-31-neon-production-cutover.md).

## Langfuse (opcjonalnie)

Backend używa SDK Python `5.4.0`. Wymaga Langfuse Cloud albo serwera self-hosted co najmniej `4.59.0`. Spany są wysyłane jako OTLP z kompresją gzip (`/api/public/otel/v1/traces`). Wersję ustala `backend/pyproject.toml`, a CI i Docker korzystają z `backend/uv.lock`. Migracja nie wymaga nowych zmiennych ani migracji bazy. Po wdrożeniu użyj testu administratora i sprawdź obserwację `teacherhelper-admin-test` oraz panel **Action required** w projekcie Langfuse; ustawienia evaluatorów, eksportów i integracji w chmurze nie są zarządzane przez repozytorium.

| Zmienna | Opis |
|---|---|
| `LANGFUSE_PUBLIC_KEY` | Klucz publiczny projektu Langfuse |
| `LANGFUSE_SECRET_KEY` | Klucz secret (tylko backend) |
| `LANGFUSE_HOST` | Domyślnie `https://cloud.langfuse.com` (SDK v5: `base_url`; region US: `https://us.cloud.langfuse.com`) |

Obserwacje z backendu mają `environment=production` — w UI Langfuse ustaw filtr Environment na **production** (lub „All”). Test: `POST /v1/admin/alerts/test-langfuse`.

### KIE — generacja i separacja wokalu

- Backend wymaga `KIE_API_KEY` i publicznego `KIE_MUSIC_CALLBACK_URL` z końcówką `/v1/webhooks/kie/music`. Ustaw `KIE_WEBHOOK_HMAC_KEY` zgodnie z [konfiguracją KIE](https://docs.kie.ai/common-api/webhook-verification). Bez klucza webhook i zlecanie separacji zwracają 503. Podpis obejmuje ID i czas w sekundach, dopuszczalne odchylenie wynosi 300 s.
- `KIE_AUDIO_HOSTS` to dokładne nazwy hostów oddzielone przecinkami. Brak zmiennej oznacza `tempfile.aiquickdraw.com,cdn1.suno.ai,cdn2.suno.ai`. Pusta lista blokuje pobieranie. Dozwolony jest wyłącznie HTTPS na porcie 443 bez przekierowań. Przed wdrożeniem sprawdź hosty używane na koncie KIE.
- Od migracji `018_kie_tasks` import wymaga zarejestrowanego właściciela. Starsze ID zwracają 404, istniejące pliki pozostają dostępne. Ponowny import tego samego nagrania zwraca istniejący plik w jego pierwotnym projekcie.
- Przy separacji webhook wyzwala odczyt [rekordu KIE](https://docs.kie.ai/suno-api/separate-vocals). Zapis obu ścieżek i ukończenie zadania są jedną transakcją PostgreSQL. Powtórzenie po sukcesie zwraca 200 bez pobierania. Brak wpisu przy wczesnym callbacku daje 503, a przerwany zapis 502. Ponowienie wymaga kolejnej ważnej dostawy. Awaria procesu lub utrata potwierdzenia transakcji może pozostawić obiekt bez wpisu w bazie.
