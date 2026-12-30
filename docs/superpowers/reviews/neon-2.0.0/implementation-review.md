# Implementation review — TeacherHelper 2.0.0 (Neon pilot)

- **Scope:** `feature/neon-pilot`, merge base `1eb7c22` (origin/main), round 1 reviewed up to `e2d7785`; fixes in the following commit.
- **Requirements:** [ADR neon-2-0-0](../../../technical/decisions/neon-2-0-0.md), [plan and risk map R1–R7](../../plans/2026-12-30-neon-pilot-2.0.0.md), `AGENTS.md`.
- **Reviewer:** a fresh, independent reviewer agent (read-only, no external calls), then the author fixed the findings; the fix delta goes back to the same reviewer for a second round.
- **Decisions:** [review-decisions.md](review-decisions.md). The derived Kanban board (`review-decisions-kanban.html`) was **not generated** in this round; the Markdown record is canonical.

## Round 1 findings (summary)

| ID | Severity | Finding | Disposition |
| --- | --- | --- | --- |
| H1 | High | Deleted account recreated by a still-valid token; half-failed deletion locks the user out (email unique) | Fix now — REV-001 |
| H2 | High | Risk-map tests missing at required depth (R2, R3 endpoint level, R6, R7) | Fix now / Fix differently (R6) — REV-002 |
| M1 | Medium | Unknown `kid` forces a JWKS refetch per anonymous request | Fix now — REV-003 |
| M2 | Medium | JWKS refresh failure after TTL logs everyone out | Fix now — REV-004 |
| M3 | Medium | Neon connection string breaks asyncpg (`sslmode`, `channel_binding`) | Fix now — REV-005 (confirmed live before fix) |
| M4 | Medium | Neon API 404 from a wrong project/branch counted as erased | Fix now — REV-006 |
| M5 | Medium | `NEON_API_KEY` blast radius; deletion tested only with owner CLI login | Owner action before activation — REV-007 |
| M6 | Medium | Docs/config drift (root `.env.example`, AGENTS.md, diagrams, texts) | Fix now; AGENTS.md owner action — REV-008 |
| L1–L6 | Low | Clock leeway, transport errors, https origin, missing config → 500, config invariant, login redirect/errors | Fix now — REV-009 |
| Nits | — | `email-validator` unused (removed); kid-less token, existing user without email, reused old DB seed row | Informational |

## Plan coverage

All plan steps 2.1–2.7 implemented; Neon actions N1–N3 and N5 done, N4 left to the owner (secret output). Live verification: `sub`/`neon_auth.user.id` is UUID, user deletion 204 then 404, cascades on `session`/`account`, pgvector 0.8.7 + HNSW, async engine connects to the Neon pooler only after the M3 fix, plaintext connections are rejected.

## Test evidence (after fixes)

- Backend: `ruff check .` clean; `pytest` all passing (see commit CI run), including endpoint-level flows in `tests/test_neon_api_flows.py` (R2, R3), verifier tests in `tests/test_neon_auth.py` (R1, R2, M1, M2, L1), storage `tests/test_neon_storage.py` (R4), Sentry privacy `tests/test_sentry_neon.py` (R7), connection-string conversion `tests/test_config.py` (M3).
- Deliberate breakage turned tests red for: missing `emailVerified`/`iss`/`aud` checks, swallowed deletion errors, no JWKS refresh throttle, no stale cache, no leeway, no erased-identity check, 404 always treated as erased, old deletion ordering. Survivor: removing the explicit algorithm pin (PyJWT binds the JWK to EdDSA; defence in depth, not observable).
- Frontend: `npm run lint`, `npm run build` pass.
- Not verified: Google sign-in end to end, S3 against Neon, deletion with a project-scoped API key, reconnect after compute suspend (R6 smoke), cross-origin cookies. These need the owner's local configuration.

## Security and privacy

Token verification is strict (EdDSA only, origin `iss`/`aud`, required claims, UUID `sub`, `emailVerified`, not banned, 30 s leeway). Erasure fails closed and never silently succeeds on misconfiguration; a half-completed erasure is surfaced to the admin as an incident with only the user id. Sentry events from the new paths contain no tokens, keys, object keys or e-mails (tested). No secret values in the repository; Neon connection strings were piped into processes without being printed.

## Outcome

**Revise → pending round 2.** All Fix-now items are implemented with evidence; REV-002 (R6 smoke), REV-007 and REV-008 (AGENTS.md) wait for the owner. Approval requires the second review round and the owner smoke test.
