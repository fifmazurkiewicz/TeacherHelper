# Plan: przełączenie produkcji TeacherHelper na Neon (2.0.0)

**Data:** 2026-12-31
**Status:** część A (przygotowania) w toku. Wariant **in-place** (istniejące usługi Render i Vercel). Merge jest ostatnim krokiem i wymaga osobnego, jawnego „merguj” właściciela po spełnieniu bramek.
**Zależy od:** [ADR neon-2-0-0](../../technical/decisions/neon-2-0-0.md), [plan pilotażu](2026-12-30-neon-pilot-2.0.0.md).

## Decyzje właściciela (2026-12-31, przekazane przez sesję koordynującą)

| Pytanie | Decyzja |
| --- | --- |
| Dane produkcyjne | Start **od zera**. Bez migracji kont, tematów, plików i embeddingów z Supabase. Supabase zostaje nietknięty jako archiwum. Przed przełączeniem właściciel potwierdza, że nikt obcy realnie nie korzysta z aplikacji. |
| Google OAuth | **Własny klient** Google z opublikowanym ekranem zgody (wspólna aplikacja Neon jest według dokumentacji Neon tylko do developmentu). Klienta zakłada właściciel; instrukcja niżej. |
| Okno przełączenia | Od razu po przygotowaniach, ale **tylko po jawnym „przełączamy”**. |
| RODO / USA | **Ryzyko przyjęte bez dodatkowych kroków** (2026-12-31). Decyzja biznesowa właściciela, nie ocena prawna; zapisana w ADR. |
| Wariant | **In-place:** przełączenie przez zmianę zmiennych na istniejących usługach Render i Vercel oraz merge do `main`, bez równoległego stosu. |

## Bramki przed przełączeniem

Wszystkie muszą być spełnione, zanim wykonamy część B:

1. Gałąź `production` w Neonie gotowa: P1–P5 zaakceptowane przez właściciela i wykonane.
2. Własny klient Google skonfigurowany w Neon Auth gałęzi `production` (G1–G3).
3. Poświadczenie S3 i `NEON_API_KEY` dla `production` utworzone i przygotowane przez właściciela (poza czatem).
4. Lista zmiennych Neon dla Render i Vercel przygotowana do wpisania (B2, B3).
5. Potwierdzenie, że nikt obcy nie korzysta z produkcji (dane w Supabase nie przechodzą do Neon).
6. `NEON_API_KEY` produkcji ograniczony do projektu (REV-007); test usuwania konta tym kluczem w teście dymnym.
7. Draft PR zielony: CI (ruff, pytest, lint, build) i Gitleaks; drugi przegląd poprawek zamknięty.
8. Test cold startu (pierwsze żądanie po ≥5 min bezczynności compute) — REV-002.
9. Jawne „merguj” właściciela w oknie agenta.

## Ważne fakty o wdrożeniu

- **Merge do `main` = wdrożenie produkcji.** Render i Vercel wdrażają `main` automatycznie. Dlatego Auto-Deploy na Render wyłączamy przed merge.
- **Vercel buduje podglądy każdej gałęzi.** Każdy push `feature/neon-pilot` utworzył deployment Preview (45832eb, 269fd7e, e2d7785, 0773049 — wszystkie „success”), mimo zapisu w ADR „bez preview”. Podgląd nie ma `VITE_NEON_AUTH_URL`, więc logowanie jest w nim niedostępne, a sam podgląd nie dotyka Neon ani Supabase. Draft PR doda tylko komentarz bota Vercel. Render nie ma integracji z PR w GitHub (brak deploymentów i statusów Render w repo).
- **Migracje uruchamiają się przy starcie kontenera** (`backend/entrypoint.sh`: `alembic upgrade head`). Na pustej gałęzi Neon pierwsze wdrożenie utworzy schemat; wcześniejsze ręczne `upgrade head` (P1) sprawia, że start jest no-opem.
- **Frontend i Neon Auth są w różnych domenach** (`teacherhelper.fmazurkiewicz.dev` vs `*.neonauth.…neon.tech`). Lokalnie w Chrome to działało; w produkcyjnym teście dymnym trzeba sprawdzić Safari (blokada ciasteczek stron trzecich) — ryzyko R8 niżej.

## Część A — przygotowania (bez wpływu na produkcję)

### A1. Dokumentacja

Ten plan, aktualizacja ADR (decyzje produkcyjne, bramki), notatka o przestarzałych modelach (niżej).

### A2. Draft PR `feature/neon-pilot` → `main`

Tylko jako draft (uruchamia CI i Gitleaks, umożliwia przegląd). Nie oznaczamy jako gotowy, nie mergujemy. Otwarcie po potwierdzeniu właściciela, że komentarz/podgląd Vercel jest akceptowalny.

### A3. Gałąź produkcyjna Neon — propozycja (wymaga akceptacji listy)

Stan obecny (odczyt 2026-12-31): gałąź `production` (`br-late-glade-bgq0ahuq`, domyślna, endpoint `ep-royal-field-bgi7lt8s`) jest pusta — tylko schemat `neon_auth`, bez `vector`, bez tabel aplikacji. Neon Auth włączony: Google na wspólnej aplikacji, **e-mail+hasło włączone**, brak zaufanych domen, bucket `uploads` (prywatny, nieużywany przez aplikację). Auth URL: `https://ep-royal-field-bgi7lt8s.neonauth.c-9.eu-central-1.aws.neon.tech/neondb/auth` (publiczny).

Proponujemy użyć istniejącej gałęzi `production` (bez tworzenia nowej):

| # | Akcja | Cofnięcie |
| --- | --- | --- |
| P1 | `alembic upgrade head` (do `017`) na `production` z `SKIP_ADMIN_SEED=1`: rozszerzenie `vector`, tabele, indeks HNSW | `alembic downgrade base` (pusta baza) |
| P2 | Prywatny bucket `teacherhelper` na `production`; `uploads` bez zmian | Pusty bucket: `neon buckets delete teacherhelper --branch br-late-glade-bgq0ahuq` |
| P3 | Neon Auth: e-mail+hasło wyłączone (`enabled=false`) | `PATCH …/auth/email_and_password enabled=true` |
| P4 | Zaufana domena `https://teacherhelper.fmazurkiewicz.dev` | `DELETE …/auth/domains` z tą domeną |
| P5 | `allow_localhost=false` (checklista produkcyjna Neon) | `allow_localhost=true` |

Robi właściciel (sekrety): poświadczenie S3 dla `production`, klucz API ograniczony do projektu, klient Google (G1–G4).

### A4. Własny klient Google — instrukcja dla właściciela

Źródła: Neon „Set up OAuth” (sekcja Production setup), „Production checklist”, „Configure domains” (odczyt 2026-12-31).

- **G1. Google Cloud Console → APIs & Services → OAuth consent screen (Google Auth Platform):** typ **External**; nazwa aplikacji „TeacherHelper”; e-mail pomocy; logo opcjonalnie; strona główna `https://teacherhelper.fmazurkiewicz.dev`; polityka prywatności i warunki — adresy publicznych stron aplikacji; **Authorized domains:** `fmazurkiewicz.dev` oraz domena redirect URI (`neon.tech`), bo Google wymaga, by domena każdego redirect URI była na liście; branding (logo, nazwa) może wymagać weryfikacji własności `fmazurkiewicz.dev` w Google Search Console. **Zakresy:** `openid`, `.../auth/userinfo.email`, `.../auth/userinfo.profile` (dokumentacja Neon nie wymienia zakresów dla Google; to standardowe nieczułe zakresy logowania, więc publikacja nie wymaga weryfikacji Google poza brandingiem). Na koniec **Publish app** (status „In production”).
- **G2. Credentials → Create credentials → OAuth client ID:** typ **Web application**, nazwa np. „TeacherHelper prod (Neon Auth)”. **Authorized redirect URIs:** dokładnie `https://ep-royal-field-bgi7lt8s.neonauth.c-9.eu-central-1.aws.neon.tech/neondb/auth/callback/google` (bez ukośnika na końcu; to callback Neon Auth, nie adres frontendu). **Authorized JavaScript origins:** `https://teacherhelper.fmazurkiewicz.dev`.
- **G3. Neon Console → projekt → gałąź `production` → Settings → Auth → OAuth providers:** konsola nie przełącza Google ze wspólnych kluczy na własne w miejscu — trzeba **Remove Google**, potem **Add OAuth provider** → Google → wkleić Client ID i Client Secret. Na pustej produkcji przerwa w logowaniu nie ma znaczenia. Sekret tylko w konsoli, nigdy w czacie ani w repo.
- **G4. Test:** po P3–P5 i G3 — logowanie z lokalnego frontendu nie zadziała (localhost wyłączony), więc test robimy w produkcyjnym teście dymnym (B5) albo tymczasowo na gałęzi `pilot` z osobnym redirect URI dla jej Auth URL.

## Część B — przełączenie in-place (dopiero po bramkach 1–9)

Zasada: dopóki Render nie wdroży nowego commita, działa stary kod ze starymi zmiennymi (Render stosuje zmienne dopiero przy wdrożeniu), więc produkcja nie jest zepsuta przed B5. Jedyne okno niespójności to kilka minut między merge (Vercel od razu wdraża frontend 2.0.0) a zielonym health backendu w B5 — wtedy logowanie nie działa. Kroki B4–B5 wykonujemy bezpośrednio po sobie.

| Krok | Działanie | Kto |
| --- | --- | --- |
| B0 | Zapisać obecne zmienne Render (serwis API) i Vercel (Production) poza repozytorium, np. w menedżerze haseł — potrzebne do wycofania. Zanotować ID bieżącego deployu Render i Vercel. | właściciel |
| B1 | Render → serwis API → Settings → **Auto-Deploy: Off** | właściciel |
| B2 | Render → Environment: ustawić `DATABASE_URL` (pooled, `+asyncpg`), `DATABASE_URL_SYNC` (bez poolera, `+psycopg`), `NEON_AUTH_URL` (Auth URL `production`), `NEON_API_KEY`, `NEON_PROJECT_ID=mute-lake-74354686`, `NEON_BRANCH_ID=br-late-glade-bgq0ahuq`, `STORAGE_BACKEND=neon`, `NEON_STORAGE_ENDPOINT_URL`, `NEON_STORAGE_REGION=eu-central-1`, `NEON_STORAGE_BUCKET=teacherhelper`, `NEON_STORAGE_ACCESS_KEY_ID`, `NEON_STORAGE_SECRET_ACCESS_KEY`, `ADMIN_EMAILS`, `JWT_SECRET` (bez zmian), `OPENROUTER_*`, `EMBEDDINGS_BACKEND=openrouter` (jeśli bez `OPENAI_API_KEY`), `SENTRY_*`, `CORS_ORIGINS=https://teacherhelper.fmazurkiewicz.dev`. Usunąć: `SUPABASE_URL`, `SUPABASE_JWKS_URL`, `SUPABASE_JWT_AUDIENCE`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_STORAGE_BUCKET`, `JWT_EXPIRE_HOURS`, `ADMIN_SEED_*`, `SKIP_ADMIN_SEED` (migracja 007 jest już no-op). Zapisać przyciskiem **Save only** (nie „Save and deploy” ani „Save, rebuild, and deploy”), żeby stary kod nie wystartował ze zmiennymi Neon. | właściciel |
| B3 | Vercel → Project → Environment Variables (Production): `VITE_NEON_AUTH_URL` = Auth URL `production`; usunąć `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`. Zmiana zmiennych w Vercel nie wdraża niczego sama; bieżący frontend działa dalej. | właściciel |
| B4 | Draft PR → Ready for review → merge do `main` (tylko po „merguj”). Vercel wdroży frontend automatycznie; Render czeka (Auto-Deploy off). | właściciel / agent po „merguj” |
| B5 | Render → **Manual Deploy** ostatniego commita; log: `Running Alembic migrations...` bez błędów; `GET https://api-teacherhelper.fmazurkiewicz.dev/api/health/ready` → `{"status":"ok","database":"up"}` | właściciel + agent (health) |
| B6 | Frontend: upewnić się, że deployment Vercel z merge jest „Ready”; w razie potrzeby Redeploy po B3 | właściciel |
| B7 | Test dymny na produkcji (niżej) | właściciel (przeglądarka) + agent (API) |
| B8 | Render → **Auto-Deploy: On** dopiero po zielonym B7 | właściciel |

### Test dymny produkcji (B7)

1. Logowanie Google na `https://teacherhelper.fmazurkiewicz.dev` (ekran zgody pokazuje TeacherHelper, nie Neon); admin wchodzi do Asystenta. Powtórzyć w **Safari** (R8).
2. Drugie konto Google (nie-admin) trafia na ekran oczekiwania; Accept w `/admin/users` odblokowuje.
3. `POST /v1/auth/register` → 404; `/v1/auth/me` bez tokenu → 401.
4. Wgranie pliku do biblioteki i pobranie (presigned GET).
5. Jedno tanie pytanie w czacie (bez muzyki, obrazów, dźwięków); koszt w nagłówku > $0.00.
6. Usunięcie konta testowego (nie-admin) w Profilu → 204; brak wiersza w `neon_auth.user`.
7. Sentry: brak nowych błędów albo tylko oczekiwane.

## Wycofanie (wariant in-place)

- **Przed B4 (merge):** nic nie zostało wdrożone. Przywrócić zmienne z B0 w Render i Vercel (Render: **Save only**), włączyć Auto-Deploy. Produkcja działa cały czas na starym kodzie i Supabase.
- **Po B4:**
  1. Render: przywrócić zmienne z B0, potem **Rollback** do deployu zanotowanego w B0 (stary kod + Supabase).
  2. Vercel: przywrócić zmienne Production z B0, potem **Promote to Production** (Instant Rollback) deploymentu zanotowanego w B0.
  3. `main`: `git revert -m 1 <merge commit>` w osobnym PR, zanim Auto-Deploy zostanie włączony, żeby 2.0.0 nie wróciło przy następnym wdrożeniu.
- Supabase pozostaje nietknięty (bez usuwania danych, kont i bucketów), więc powrót przywraca pełny stan sprzed przełączenia.
- **Dane utworzone w Neon po przełączeniu przepadają przy wycofaniu** (nie migrujemy ich z powrotem do Supabase).

## Ryzyka przełączenia

| # | Scenariusz | Wpływ | Prawd. | Ograniczenie |
| --- | --- | --- | --- | --- |
| R8 | Safari blokuje ciasteczka Neon Auth (inna domena) i logowanie się zapętla | Wysoki | Średnie | Test w Safari w B7; przy błędzie — wycofanie i ocena własnej domeny dla Neon Auth |
| R9 | Merge wdraża backend ze starymi zmiennymi (Auto-Deploy) albo stary kod startuje ze zmiennymi Neon („Save and deploy”) | Wysoki | Niskie | B1 przed B4; B2 tylko „Save only”; B5 zaraz po B4 |
| R10 | `redirect_uri_mismatch` przy logowaniu | Wysoki | Średnie | Dokładny redirect URI z G2; test w B7 |
| R11 | Przestarzały domyślny model OpenRouter (czat 404 „no longer available”) | Średni | Wysokie | Jawne `OPENROUTER_MODEL`/`OPENROUTER_IMAGE_MODEL` w Render; poprawka domyślnych poza zakresem 2.0.0 |

## Poza zakresem Neona: przestarzałe domyślne modele

Publiczna lista `https://openrouter.ai/api/v1/models` (odczyt 2026-12-31) nie zawiera dwóch domyślnych modeli z `backend/teacher_helper/config.py`:

- `OPENROUTER_MODEL=google/gemini-3.1-flash-lite-preview` — brak (jest `google/gemini-3.1-flash-lite`; czat zwracał 404 lokalnie).
- `OPENROUTER_IMAGE_MODEL=google/gemini-3.1-flash-image-preview` — brak (jest `google/gemini-3.1-flash-image`).
- `OPENROUTER_MODULE_MODEL=google/gemini-3-flash-preview` i `OPENROUTER_MUSIC_MODEL=google/lyria-3-pro-preview` — nadal na liście.
- `openai/text-embedding-3-small` nie występuje na liście modeli czatu, ale embeddingi przez OpenRouter działały na żywo (2026-12-30).

Zmiana domyślnych wartości (`config.py`, `.env.example`, `AGENTS.md`) czeka na decyzję właściciela; do tego czasu ustawiamy modele jawnie w zmiennych środowiska.
