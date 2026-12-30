# Changelog

## 2.0.0 — pilotaż Neon (niewydany, gałąź `feature/neon-pilot`)

Decyzja: [ADR neon-2-0-0](docs/technical/decisions/neon-2-0-0.md). Supabase i obecne wdrożenie zostają bez zmian do zgody właściciela na przełączenie; wycofanie = poprzedni tag.

### Zmiany niekompatybilne

- Supabase zastąpiony przez Neon: Postgres z pgvector, Neon Auth (Managed Better Auth) i Neon Object Storage.
- Logowanie tylko przez Google. Usunięte: logowanie hasłem, rejestracja (`/v1/auth/register`, `/v1/auth/login`, strona `/register`), reset hasła w panelu admina (`POST /v1/admin/users/{id}/reset-password`).
- Start od zera: bez migracji kont i danych z Supabase.
- Migracja `007` nie tworzy już konta admina z hasłem; admin = `ADMIN_EMAILS`.
- Nowe i usunięte zmienne: [configuration.md](docs/technical/configuration.md#200--neon-pilotaż-adr).

### Bezpieczeństwo i prywatność

- Backend weryfikuje tokeny Neon Auth: EdDSA z JWKS, `iss`/`aud`, `exp`, `sub` jako UUID, `emailVerified`, brak blokady konta. Bramka akceptacji kont bez zmian.
- Usunięcie konta usuwa użytkownika w Neon Auth (jedno wywołanie, bez ponowień); bez konfiguracji Neon API usuwanie konta zwraca 503, zanim cokolwiek zostanie skasowane.
- Linki do pobrania plików: presigned GET, najwyżej 7 dni.

### Zależności

- Backend: `python-jose` i `bcrypt` → `pyjwt[crypto]`, dodany `boto3`.
- Frontend: `@supabase/supabase-js` → `@neon/auth` 0.9.0.
