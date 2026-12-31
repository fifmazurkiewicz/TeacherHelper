# ADR: TeacherHelper 2.0.0 na Neonie (pilotaż)

**Data:** 2026-12-30
**Status:** zaakceptowany (2026-12-30, właściciel zaakceptował commit 45832eb); przygotowanie produkcji rozpoczęte 2026-12-31, przełączenie czeka na „merguj” właściciela ([plan przełączenia](../../superpowers/plans/2026-12-31-neon-production-cutover.md))
**Zastępuje po akceptacji przełączenia:** [supabase-auth.md](supabase-auth.md), [supabase-storage.md](supabase-storage.md)

## Kontekst

Koszt Supabase Pro jest głównym powodem sprawdzenia alternatyw (research w repo `fabryka`, `docs/09-alternatywy-supabase.md`). Właściciel utworzył projekt Neon `mute-lake-74354686` (region Frankfurt, `aws-eu-central-1`) z włączonymi Managed Better Auth (Neon Auth) i Object Storage. Realtime, Functions i AI Gateway są wyłączone, bo TeacherHelper z nich nie korzysta.

Dziś Supabase pełni trzy role: Postgres z pgvector (dostęp przez SQLAlchemy i Alembic, bez RLS), Auth (`supabase-js` na froncie, weryfikacja JWT przez JWKS w `security/supabase_jwt.py`) i Storage (`SupabaseStorage` za `STORAGE_BACKEND`, signed URL).

## Decyzja

Wersja **2.0.0** to twarda wymiana Supabase na Neon na gałęzi `feature/neon-pilot`, **bez przełącznika** dostawcy w kodzie:

- **Baza:** Neon Postgres, gałąź `pilot`. Schemat odtwarza Alembic na pustej bazie, w tym `CREATE EXTENSION vector` i indeksy HNSW.
- **Logowanie:** tylko Google przez Neon Auth (`@neon/auth` na froncie). Usuwamy logowanie hasłem, rejestrację e-mail i rejestrację lokalną (`routes_auth.py`) oraz wysyłkę maili weryfikacyjnych. Weryfikację e-maila zapewnia Google; backend wymaga `emailVerified: true` w tokenie.
- **Weryfikacja tokenu w backendzie:** JWKS `<NEON_AUTH_URL>/.well-known/jwks.json`, algorytm przypięty do EdDSA (Ed25519), `iss` i `aud` równe originowi adresu Neon Auth, `exp` (tokeny żyją 15 min). `python-jose` nie obsługuje EdDSA, więc weryfikator przechodzi na PyJWT z `cryptography` (do potwierdzenia w implementacji).
- **Profil i bramka:** tabela `users`, `is_approved`, rola admina i `ADMIN_EMAILS` zostają po naszej stronie bez zmian. `users.id` = `sub` z tokenu (`neon_auth.user.id`).
- **Pliki:** nowy adapter S3 (path-style, presigned GET, najwyżej 7 dni ważności; używamy krótkiego czasu jak dziś) w miejsce `SupabaseStorage`. `STORAGE_BACKEND` przyjmuje `local` lub `neon`.
- **Usuwanie konta (RODO):** odpowiednik `_delete_supabase_identity` przez Neon API `DELETE /projects/{project_id}/branches/{branch_id}/auth/users/{auth_user_id}` (beta, nieodwracalne, nieidempotentne: bez automatycznych ponowień).
- **Sentry:** włączone od razu zgodnie z `AGENTS.md`: wyłączone bez konfiguracji, tylko metadane techniczne, bez treści użytkownika; zdarzenie zweryfikowane na danych syntetycznych przed włączeniem wysyłki.
- **Dane:** start od zera. Bez migracji tematów, plików, embeddingów i kont (decyzja właściciela 2026-12-30).
- **Wersja:** `2.0.0` w `backend/pyproject.toml`, `frontend/package.json` i nowym `CHANGELOG.md`.

## Wycofanie

Brak przełącznika oznacza, że wycofanie to powrót do ostatniego tagu sprzed 2.0.0 i nietkniętego Supabase. Dlatego:

- Supabase i obecne wdrożenie (Vercel, Render) pozostają działające i niezmienione do jawnej zgody właściciela na przełączenie.
- Gałąź 2.0.0 nie trafia na `main` bez tej zgody (deploy z `main` jest automatyczny).
- Testy pilotażu tylko lokalnie (`127.0.0.1:18080` i `:8080`) z bazą Neon. Uwaga (2026-12-31): Vercel automatycznie buduje Preview każdej gałęzi, więc pushe `feature/neon-pilot` mają podglądy; bez `VITE_NEON_AUTH_URL` logowanie jest w nich niedostępne. Render nie buduje podglądów.
- Po przełączeniu: wycofanie przez Rollback w Render, Promote poprzedniego deploymentu w Vercel i `git revert` merge commita; dane utworzone w Neon po przełączeniu przepadają.

## Produkcja (decyzje 2026-12-31)

- **Dane:** produkcja na Neon startuje od zera; konta i materiały z Supabase nie są migrowane. Supabase zostaje nietknięty jako archiwum. Przed przełączeniem właściciel potwierdza, że nikt obcy realnie nie korzysta z aplikacji.
- **Google:** własny klient OAuth z opublikowanym ekranem zgody zamiast wspólnej aplikacji Neon (Neon: „Don't use the Neon Google client for your production apps”).
- **Gałąź:** istniejąca domyślna gałąź `production` (`br-late-glade-bgq0ahuq`); P1–P5 wykonane 2026-12-31 po akceptacji właściciela.
- **Merge = wdrożenie produkcji** (Auto-Deploy z `main`); kolejność kroków, test dymny i wycofanie w [planie przełączenia](../../superpowers/plans/2026-12-31-neon-production-cutover.md).
- **RODO / USA (2026-12-31):** właściciel przyjmuje ryzyko przechowywania danych przez spółkę amerykańską (Neon/Databricks, region Frankfurt) **bez dodatkowych kroków** (bez osobnej oceny DPA/SCC przed startem). To decyzja biznesowa właściciela, **nie ocena prawna**.
- **Wariant przełączenia (uproszczony 2026-12-31):** nikt realnie nie korzysta z produkcji, więc merge do `main` po „merguj” właściciela; backend na nowej usłudze na nowym koncie Render, stara usługa do zawieszenia; frontend na istniejącym projekcie Vercel. Gałąź Neon `production` przygotowana (P1–P5).

## Ryzyka przyjęte przez właściciela (2026-12-30)

- **Jurysdykcja USA:** właściciel akceptuje, że dane przechowuje spółka amerykańska (Neon/Databricks), mimo regionu Frankfurt. To decyzja biznesowa, **nie ocena prawna**. Przy danych nauczycieli objętych RODO warto wykonać ocenę prawną (DPA, SCC) przed produkcją.
- **Brak automatycznych kopii zapasowych** na planie Free: przyjęte.
- **Wspólna aplikacja OAuth Neon:** Neon przeznacza ją tylko do developmentu i testów przedprodukcyjnych (ekran zgody nie pokazuje TeacherHelper). Rozstrzygnięte 2026-12-31: produkcja używa własnego klienta Google.
- **Cold start** planu Free (scale-to-zero): akceptowany.

## Weryfikacja w Fazie 1

Sprawdzone na żywo na gałęzi `pilot` (2026-12-30, szczegóły w dzienniku akcji planu):

1. **`sub` jest UUID:** `neon_auth.user.id` ma typ `uuid`, a API tworzy użytkowników z identyfikatorem UUID. Typ `users.id` zostaje.
2. **E-mail+hasło da się wyłączyć:** `PATCH …/auth/email_and_password` z `enabled=false`; wyłączone na `pilot`. Backend nadal wymaga `emailVerified`.
3. **Usuwanie użytkownika:** `DELETE …/auth/users/{id}` zwraca 204 i usuwa wiersz z `neon_auth.user`; `session` i `account` usuwają się kaskadowo; ponowne wywołanie zwraca 404 (traktowane jako już usunięte).
4. **pgvector:** wersja 0.8.7 na Postgresie 18.7; indeks HNSW tworzy się z migracji.

Ustalenia z niezależnego przeglądu (2026-12-30, [decyzje](../../superpowers/reviews/neon-2.0.0/review-decisions.md)):

- **Kolejność usuwania konta:** pliki → usunięcie profilu w transakcji (flush) → Neon API → commit. Błąd Neon cofa transakcję; błąd commitu po udanym Neon zapisuje incydent `account_erasure_incomplete` dla administratora.
- **Tokeny usuniętych kont** są odrzucane przez 30 min (dłużej niż 15-min TTL) z pamięci procesu. Wystarcza na Render Free (jeden proces); po restarcie ochrona znika, a przy wielu instancjach trzeba tabeli.
- **404 z Neon API** uznajemy za „już usunięty” tylko po potwierdzeniu, że gałąź z Neon Auth istnieje (błędny projekt/gałąź też daje 404).
- **Niezmiennik konfiguracji:** „tylko Google” zależy od ustawienia Neon Auth `email_and_password.enabled=false` na gałęzi używanej przez aplikację; sprawdzić przed przełączeniem produkcji.
- **Klucz `NEON_API_KEY`:** przed aktywacją użyć klucza ograniczonego do projektu i powtórzyć test usuwania tym typem klucza (test T1 użył logowania właściciela w CLI). Zły zakres kończy się 502, nie cichym sukcesem.
- **Connection string Neon:** `sslmode`/`channel_binding` są mapowane na `ssl` asyncpg (bez tego API nie łączy się z Neon — sprawdzone na żywo); `pool_pre_ping` odrzuca martwe połączenia po uśpieniu compute.

Otwarte do smoke testu z właścicielem:

- Kształt `getSession()` sprawdzony w kodzie SDK `@neon/auth` 0.9.0 (`session.token` = JWT z nagłówka `set-auth-jwt`); do potwierdzenia przy pierwszym logowaniu Google.
- Typ klucza API wymaganego przez backend do usuwania użytkownika (test T1 użył logowania właściciela w CLI).
- Pula asyncpg z poolerem Neon i cold start.
- Ciasteczka cross-origin przy froncie na innej domenie niż Neon Auth.

## Konsekwencje

- Usuwamy zmienne `SUPABASE_*` i `VITE_SUPABASE_*`; nowe nazwy w `.env.example` i `docs/technical/configuration.md` (wartości ustawia właściciel lokalnie).
- Diagram docelowy: [neon-2.0.0.architecture.html](../../architecture/neon-2.0.0.architecture.html) (źródło `neon-2.0.0.architecture.json`).
- Plan i scenariusze testów: [plan pilotażu](../../superpowers/plans/2026-12-30-neon-pilot-2.0.0.md), mapa ryzyka w [testing-strategy.md](../../testing-strategy.md).

## Źródła

- [Neon Auth: JWT plugin](https://neon.com/docs/auth/guides/plugins/jwt), [Authentication flow](https://neon.com/docs/auth/authentication-flow), [About Neon Auth](https://neon.com/docs/auth/about)
- [Delete auth user (API)](https://neon.com/docs/reference/api/auth/delete-branch-neon-auth-user)
- [Object Storage: objects](https://neon.com/docs/storage/objects), [S3 compatibility](https://neon.com/docs/storage/s3-compatibility), [authentication](https://neon.com/docs/storage/authentication), [FAQ](https://neon.com/faqs/s3-compatible-storage-without-aws-account)
- [pgvector na Neonie](https://neon.com/docs/extensions/pgvector)
