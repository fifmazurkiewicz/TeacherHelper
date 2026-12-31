# Review decisions — TeacherHelper 2.0.0 (Neon pilot)

Canonical record for [implementation-review.md](implementation-review.md). Round 1, 2026-12-30.

## REV-001 — Erased account could be recreated; half-failed erasure locked the user out

- Finding: `implementation-review.md` H1
- Severity: high
- Impact: security/privacy (GDPR erasure), correctness
- Decision: Fix now
- Owner: implementing agent; owner informed
- Rationale: erasure must not be undone by a 15-minute token, and a partial failure must not leave a permanent 500.
- Status: verified
- Follow-up: profile deleted in the transaction before the Neon call, rollback on Neon failure, incident `account_erasure_incomplete` on commit failure; erased identities rejected for 30 min (in-process, documented limitation); same e-mail with a new identity returns 409 `account_email_conflict`.
- Evidence: `backend/tests/test_neon_api_flows.py` (deletion, retry after Neon failure, timeout, DB rejection before Neon, commit failure, token reuse after erasure, email conflict); mutation of ordering and erased-identity check turned tests red.

## REV-002 — Risk-map tests missing at required depth

- Finding: `implementation-review.md` H2
- Severity: high
- Impact: plan fidelity, user access, privacy
- Decision: Fix now (R2, R3, R7); Fix differently (R6)
- Owner: implementing agent; owner for R6 smoke
- Rationale: R2/R3 now run through the real app with only DB, Neon HTTP and storage faked; R7 uses real Sentry envelopes. R6 (reconnect after Neon compute suspend) cannot be exercised without a real suspended compute, so `pool_pre_ping=True` is added and verified by a live smoke after idle instead of a unit test.
- Status: in progress (R6 smoke pending)
- Follow-up: owner smoke test — first request after ≥5 min idle succeeds.
- Evidence: `tests/test_neon_api_flows.py`, `tests/test_sentry_neon.py`; `infrastructure/db/session.py`.

## REV-003 — Unknown `kid` forced a JWKS refetch per anonymous request

- Finding: `implementation-review.md` M1
- Severity: medium
- Impact: operations, availability
- Decision: Fix now
- Owner: implementing agent
- Rationale: unauthenticated amplification towards Neon Auth.
- Status: verified
- Follow-up: forced refresh at most once per 60 s, behind an `asyncio.Lock`.
- Evidence: `test_random_key_ids_cannot_flood_neon_with_jwks_requests`; mutation (interval 0) turned it red.

## REV-004 — JWKS refresh failure logged everyone out

- Finding: `implementation-review.md` M2
- Severity: medium
- Impact: user access
- Decision: Fix now
- Owner: implementing agent
- Rationale: a Neon Auth blip should not end valid sessions.
- Status: verified
- Follow-up: stale keys served for up to 24 h when refresh fails.
- Evidence: `test_cached_keys_keep_users_signed_in_during_auth_outage`; mutation turned it red.

## REV-005 — Neon connection string broke asyncpg

- Finding: `implementation-review.md` M3
- Severity: medium
- Impact: correctness (API could not reach the database)
- Decision: Fix now
- Owner: implementing agent
- Rationale: confirmed live (`TypeError: connect() got an unexpected keyword argument 'sslmode'`).
- Status: verified
- Follow-up: `sslmode` → asyncpg `ssl`, `channel_binding` dropped; `pool_pre_ping` added.
- Evidence: `tests/test_config.py::test_neon_connection_string_works_with_asyncpg`; live `SELECT 1` through the Neon pooler succeeded; plaintext connection rejected by Neon.

## REV-006 — 404 from a wrong project/branch counted as erased

- Finding: `implementation-review.md` M4
- Severity: medium
- Impact: privacy (GDPR)
- Decision: Fix now
- Owner: implementing agent
- Rationale: live check showed both cases return 404 (different bodies).
- Status: verified
- Follow-up: on 404, one read-only check that the branch's Neon Auth exists; otherwise 502 and the profile is kept.
- Evidence: `test_identity_already_gone_on_existing_branch_completes_deletion`, `test_404_from_wrong_branch_is_not_treated_as_erasure`.

## REV-007 — `NEON_API_KEY` scope and deletion with that key type

- Finding: `implementation-review.md` M5
- Severity: medium
- Impact: security (blast radius), privacy
- Decision: Fix now (owner action before activation)
- Owner: project owner
- Rationale: the key and its scope are created by the owner; the agent does not handle secret values.
- Status: open
- Follow-up: create a project-scoped key, set it locally, repeat the account-deletion smoke test with it.
- Evidence: ADR "Ustalenia z niezależnego przeglądu".

## REV-008 — Docs and configuration drift

- Finding: `implementation-review.md` M6
- Severity: medium
- Impact: operations, plan fidelity
- Decision: Fix now; AGENTS.md by its maintainer
- Owner: implementing agent; AGENTS.md maintainer/owner
- Rationale: root `.env.example`, `core-auth.md`, `current-architecture.md`, `configuration.md` (history marker), KIE error text and app version fixed. AGENTS.md is maintained by another agent and was not edited in this change.
- Status: in progress (AGENTS.md: Stack/Supabase facts, admin seed, OAuth callback)
- Follow-up: owner or AGENTS.md maintainer updates the 2.0.0 facts when the switch is approved.
- Evidence: diff of the fix commit.

## REV-009 — Low findings L1–L6

- Finding: `implementation-review.md` L1–L6
- Severity: low
- Impact: user access, operations
- Decision: Fix now
- Owner: implementing agent
- Rationale: small, contained fixes.
- Status: verified
- Follow-up: 30 s leeway; transport errors → 502 "unknown state"; https required for `NEON_AUTH_URL` (http only for localhost); missing auth config → 503; Google-only invariant recorded in ADR; login page redirects signed-in users and shows OAuth errors via `errorCallbackURL`.
- Evidence: `test_small_clock_skew_between_neon_and_backend_is_tolerated`, `test_neon_timeout_reports_unknown_state_and_keeps_profile`, `test_missing_auth_configuration_is_reported_as_unavailable`; frontend lint/build.
