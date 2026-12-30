# ADR: TeacherHelper 2.0.0 na Neonie (pilotaż)

**Data:** 2026-12-30
**Status:** zaakceptowany (2026-12-30, właściciel zaakceptował commit 45832eb)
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
- Testy pilotażu tylko lokalnie (`127.0.0.1:18080` i `:8080`) z bazą Neon; bez preview na Render lub Vercel.

## Ryzyka przyjęte przez właściciela (2026-12-30)

- **Jurysdykcja USA:** właściciel akceptuje, że dane przechowuje spółka amerykańska (Neon/Databricks), mimo regionu Frankfurt. To decyzja biznesowa, **nie ocena prawna**. Przy danych nauczycieli objętych RODO warto wykonać ocenę prawną (DPA, SCC) przed produkcją.
- **Brak automatycznych kopii zapasowych** na planie Free: przyjęte.
- **Wspólna aplikacja OAuth Neon:** Neon przeznacza ją tylko do developmentu i testów przedprodukcyjnych (ekran zgody nie pokazuje TeacherHelper). Przed przełączeniem produkcji do ponownej oceny: własny klient Google i opublikowany ekran zgody.
- **Cold start** planu Free (scale-to-zero): akceptowany.

## Do zweryfikowania w Fazie 1 (nie zakładamy)

1. Czy `sub` jest zawsze UUID. Wszystkie `user_id` są typu UUID; jeśli nie, kolumna mapująca albo zmiana typu (przy starcie od zera tańsza).
2. Czy w Neon Auth da się wyłączyć logowanie e-mail+hasło. Dokumentacja tego nie mówi; jeśli nie, backend i tak odrzuca tokeny bez `emailVerified`, a frontend nie pokazuje tej ścieżki. Ograniczanie rejestracji jest w Neon Auth dopiero zapowiadane, więc nadal chroni nas bramka `is_approved`.
3. Kształt odpowiedzi `getSession()` (`session.token` kontra `access_token`; dokumentacja jest niespójna).
4. Czy `DELETE` użytkownika usuwa też `neon_auth.session` i `neon_auth.account` (dokumentacja wspomina tylko `neon_auth.users_sync`) i jaki typ klucza API jest wymagany.
5. Zgodność puli asyncpg z poolerem Neon i cold startem (timeouty, `pool_pre_ping`).
6. Ciasteczka cross-origin (`credentials: 'include'`, Safari ITP) przy froncie na Vercel i Neon Auth w innej domenie.

## Konsekwencje

- Usuwamy zmienne `SUPABASE_*` i `VITE_SUPABASE_*`; nowe nazwy w `.env.example` i `docs/technical/configuration.md` (wartości ustawia właściciel lokalnie).
- Diagram docelowy: [neon-2.0.0.architecture.html](../../architecture/neon-2.0.0.architecture.html) (źródło `neon-2.0.0.architecture.json`).
- Plan i scenariusze testów: [plan pilotażu](../../superpowers/plans/2026-12-30-neon-pilot-2.0.0.md), mapa ryzyka w [testing-strategy.md](../../testing-strategy.md).

## Źródła

- [Neon Auth: JWT plugin](https://neon.com/docs/auth/guides/plugins/jwt), [Authentication flow](https://neon.com/docs/auth/authentication-flow), [About Neon Auth](https://neon.com/docs/auth/about)
- [Delete auth user (API)](https://neon.com/docs/reference/api/auth/delete-branch-neon-auth-user)
- [Object Storage: objects](https://neon.com/docs/storage/objects), [S3 compatibility](https://neon.com/docs/storage/s3-compatibility), [authentication](https://neon.com/docs/storage/authentication), [FAQ](https://neon.com/faqs/s3-compatible-storage-without-aws-account)
- [pgvector na Neonie](https://neon.com/docs/extensions/pgvector)
