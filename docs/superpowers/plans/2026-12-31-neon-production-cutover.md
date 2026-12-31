# Plan: produkcja TeacherHelper 2.0.0 na Neon (wersja uproszczona)

**Data:** 2026-12-31
**Status:** gałąź `production` w Neonie przygotowana (P1–P5). Jedyna bramka: jawne **„merguj”** właściciela w oknie agenta.
**Zależy od:** [ADR neon-2-0-0](../../technical/decisions/neon-2-0-0.md), [plan pilotażu](2026-12-30-neon-pilot-2.0.0.md).

## Decyzje właściciela (2026-12-31)

- Nikt realnie nie korzysta z produkcji, więc przełączamy prosto: merge do `main`; to, że wdrożenie od razu trafi na produkcję, jest akceptowane.
- Produkcja startuje **od zera** (bez migracji kont i materiałów). **Supabase zostaje nietknięty** jako archiwum.
- Backend na **nowym koncie Render** (nowa usługa). Stara usługa Render zostaje do zawieszenia przez właściciela.
- Własny klient Google z opublikowanym ekranem zgody.
- RODO / USA: ryzyko przyjęte bez dodatkowych kroków — decyzja biznesowa właściciela, nie ocena prawna (ADR).

## Gałąź `production` w Neonie (wykonane 2026-12-31, po akceptacji właściciela)

Projekt `mute-lake-74354686`, gałąź `production` = `br-late-glade-bgq0ahuq`, endpoint `ep-royal-field-bgi7lt8s`.
Auth URL (publiczny): `https://ep-royal-field-bgi7lt8s.neonauth.c-9.eu-central-1.aws.neon.tech/neondb/auth`.

| # | Co zrobiono | Wynik | Jak cofnąć |
| --- | --- | --- | --- |
| P1 | `alembic upgrade head` (`SKIP_ADMIN_SEED=1`) | `017_user_approval_notification`, pgvector 0.8.7, `ix_file_chunks_embedding_hnsw`, 13 tabel, `users` puste | `alembic downgrade base` |
| P2 | Bucket `teacherhelper` (prywatny); `uploads` bez zmian | utworzony | Pusty: `neon buckets delete teacherhelper --project-id mute-lake-74354686 --branch br-late-glade-bgq0ahuq` |
| P3 | E-mail+hasło wyłączone (poprzednio włączone) | rejestracja e-mail → `EMAIL_PASSWORD_SIGN_UP_DISABLED` | `neon api -X PATCH /projects/mute-lake-74354686/branches/br-late-glade-bgq0ahuq/auth/email_and_password -F enabled=true` |
| P4 | Zaufana domena `https://teacherhelper.fmazurkiewicz.dev` | dodana | `neon neon-auth domain delete https://teacherhelper.fmazurkiewicz.dev --project-id mute-lake-74354686 --branch br-late-glade-bgq0ahuq` |
| P5 | `allow_localhost=false` (poprzednio `true`) | wyłączone | `neon neon-auth domain allow-localhost enable --project-id mute-lake-74354686 --branch br-late-glade-bgq0ahuq` |

Google na tej gałęzi nadal na wspólnej aplikacji Neon (`type: shared`) — zamienia ją właściciel w kroku 1.

## Kroki właściciela (sekrety tylko w panelach, nigdy w czacie)

### 1. Google (własny klient)

1. Google Cloud Console → Google Auth Platform → **Branding**: nazwa „TeacherHelper”, e-mail pomocy, strona `https://teacherhelper.fmazurkiewicz.dev`, linki do polityki prywatności i warunków; **Authorized domains:** `fmazurkiewicz.dev` i `neon.tech` (domena redirect URI). **Audience:** External → **Publish app**. **Data access (zakresy):** `openid`, `userinfo.email`, `userinfo.profile`.
2. **Clients → Create client → Web application**:
   - Authorized JavaScript origins: `https://teacherhelper.fmazurkiewicz.dev`
   - Authorized redirect URIs: `https://ep-royal-field-bgi7lt8s.neonauth.c-9.eu-central-1.aws.neon.tech/neondb/auth/callback/google` (dokładnie, bez `/` na końcu)
3. Neon Console → projekt → gałąź `production` → **Auth → OAuth providers**: przy Google **Remove**, potem **Add OAuth provider → Google**, wkleić Client ID i Client Secret (konsola nie zamienia wspólnych kluczy na własne w miejscu).

### 2. Neon (gałąź `production`)

1. **Object Storage → Credentials → Create** (gałąź `production`): zapisać endpoint, Access Key ID i Secret.
2. **Organization settings → API keys → Create**: jeśli jest wybór, klucz ograniczony do projektu `mute-lake-74354686` (REV-007). Zapisać jako `NEON_API_KEY`.
3. **Connect** (gałąź `production`, baza `neondb`): skopiować connection string **pooled** (→ `DATABASE_URL`, prefiks `postgresql+asyncpg://`) i **bez poolera** (→ `DATABASE_URL_SYNC`, prefiks `postgresql+psycopg://`). Parametry `sslmode`/`channel_binding` mogą zostać.

### 3. Render (nowe konto)

New → **Web Service** → repo `fifmazurkiewicz/TeacherHelper`, gałąź `main`:

- Runtime **Docker**, Dockerfile path `./backend/Dockerfile`, Docker build context `.` (korzeń repo), region **Frankfurt**, plan **Free**, Health Check Path `/api/health`.
- Zmienne: `DATABASE_URL`, `DATABASE_URL_SYNC`, `NEON_AUTH_URL` (Auth URL wyżej), `NEON_API_KEY`, `NEON_PROJECT_ID=mute-lake-74354686`, `NEON_BRANCH_ID=br-late-glade-bgq0ahuq`, `STORAGE_BACKEND=neon`, `NEON_STORAGE_ENDPOINT_URL`, `NEON_STORAGE_REGION=eu-central-1`, `NEON_STORAGE_BUCKET=teacherhelper`, `NEON_STORAGE_ACCESS_KEY_ID`, `NEON_STORAGE_SECRET_ACCESS_KEY`, `ADMIN_EMAILS`, `JWT_SECRET` (losowy, ≥32 znaki), `OPENROUTER_API_KEY`, `OPENROUTER_MODEL=google/gemini-3.1-flash-lite`, `OPENROUTER_IMAGE_MODEL=google/gemini-3.1-flash-image`, `EMBEDDINGS_BACKEND=openrouter`, `CORS_ORIGINS=https://teacherhelper.fmazurkiewicz.dev`, `OPENAPI_DOCS=false`, `VIDEO_GENERATION_ENABLED=false`; opcjonalnie `SENTRY_ENABLED`, `SENTRY_DSN`, `SENTRY_ENVIRONMENT=production`, Langfuse, KIE/ElevenLabs/Tavily jak dotąd (pełna lista: `docs/technical/configuration.md`).
- Settings → **Custom Domains** → `api-teacherhelper.fmazurkiewicz.dev`.
- Start kontenera uruchamia `alembic upgrade head` — na przygotowanej bazie to no-op.

### 4. Cloudflare DNS

Rekord `api-teacherhelper` (CNAME) → nowy host `<usługa>.onrender.com` z kroku 3, **DNS only** (szara chmurka), żeby Render wystawił certyfikat. Rekord frontendu bez zmian.

### 5. Vercel (istniejący projekt)

Settings → Environment Variables (Production): dodać `VITE_NEON_AUTH_URL` = Auth URL wyżej; usunąć `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`. `VITE_API_URL` zostaje (ta sama domena API).

### 6. Merge i test

1. Właściciel pisze **„merguj”** → merge PR do `main` (Vercel wdraża frontend; nowa usługa Render wdraża backend).
2. `GET https://api-teacherhelper.fmazurkiewicz.dev/api/health/ready` → `{"status":"ok","database":"up"}`; jeśli Vercel zbudował przed zmianą zmiennych — **Redeploy**.
3. Test w przeglądarce: logowanie Google (ekran zgody „TeacherHelper”; także w Safari), drugie konto → ekran oczekiwania → Accept, wgranie i pobranie pliku, jedno tanie pytanie w czacie, usunięcie konta testowego.
4. Stara usługa Render: zawiesić (Suspend), nie usuwać.

## Wycofanie

- Vercel: **Instant Rollback** do poprzedniego deploymentu Production i przywrócenie zmiennych Supabase.
- Render: wznowić starą usługę (Resume) i skierować `api-teacherhelper` z powrotem na jej host w Cloudflare.
- `main`: `git revert -m 1 <merge commit>`, żeby kolejne wdrożenie nie przywróciło 2.0.0.
- Supabase nietknięty, więc powrót przywraca stan sprzed przełączenia. Dane utworzone w Neon po przełączeniu przepadają.

## Ryzyka

| Scenariusz | Ograniczenie |
| --- | --- |
| Safari blokuje ciasteczka Neon Auth (inna domena) | Test w Safari; przy błędzie wycofanie i ocena własnej domeny dla Neon Auth |
| `redirect_uri_mismatch` | Dokładny redirect URI z kroku 1.2 |
| Domyślny model OpenRouter wycofany (czat 404) | Jawne `OPENROUTER_MODEL` / `OPENROUTER_IMAGE_MODEL` w Render |
| Certyfikat API nie wystawiony (proxy Cloudflare) | Rekord „DNS only” |

## Poza zakresem Neona: przestarzałe domyślne modele

Publiczna lista `https://openrouter.ai/api/v1/models` (2026-12-31) nie zawiera domyślnych `google/gemini-3.1-flash-lite-preview` (następnik `google/gemini-3.1-flash-lite`) ani `google/gemini-3.1-flash-image-preview` (następnik `google/gemini-3.1-flash-image`); `google/gemini-3-flash-preview` i `google/lyria-3-pro-preview` są. Embeddingi `openai/text-embedding-3-small` przez OpenRouter działały na żywo. Zmiana domyślnych wartości w `config.py`, `.env.example` i `AGENTS.md` czeka na decyzję właściciela.
