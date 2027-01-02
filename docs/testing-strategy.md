# Testing strategy

Draft Sentry risk map. Scope: `technical/sentry.md`, owner-approved privacy/errors-only contract, existing entrypoints and `AGENTS.md`. Unconfirmed ratings are conservative and never lower required depth; this change does not claim a complete product-wide audit.

| User/business scenario | Impact | Likelihood | Required tests | Source |
| --- | --- | --- | --- | --- |
| Private application content or credentials leave the app | High | Medium (new integration; assumption) | Real SDK envelope integration, nested sentinels, deliberate filter-removal failure | Approved privacy scope |
| Monitoring failure prevents app operation | High | Medium (external service) | Missing, invalid, disabled configuration and init/transport outage integration | Fail-safe requirement |
| Background failure is silent or duplicated | Medium | Medium (caught errors) | Terminal logged error and duplicate capture integration | Existing jobs |
| Expected denials/cancellation/budget outcomes flood monitoring | Medium | Medium | Expected-error regressions | Existing authorization and spend controls |
| Untrusted URLs, paths or exception fields disclose user data | High | Medium | Actual emitted payload attack cases | Privacy scope and AGENTS untrusted-data rule |

## Evidence and existing profile

pytest/FastAPI TestClient backend and existing Vitest frontend. Component commands are in AGENTS.md and package manifests. Existing suites remain authoritative.

## QA phases and useful tests

Requirements review → red regression → implementation → green tests → deliberate privacy break → independent review → CI → separate staging activation. Use SDK transport/API/browser integration; no paid-provider or load test is needed for this bounded adapter.

## Agent quality boosts

Inspect actual envelopes, use sentinel strings in nested input, and ask a fresh reviewer to trace failure paths. Mock only the external transport, not capture/init behavior.

## Cookbook

Backend: `tests/test_sentry_monitoring.py`, run `uv run pytest tests/test_sentry_monitoring.py -q` from backend. Use synthetic data and an in-memory Sentry Transport. Frontend uses existing Vitest transport tests plus lint/types/build. Record regressions and actual results in the Sentry task evidence; hosted activation stays open until a real synthetic event is verified.

## Langfuse SDK compatibility (v5)

Change-specific risk map and requirements: `.agent/context/changes/langfuse-v4/plan.md`. Use a real Langfuse client and in-memory OpenTelemetry exporter with synthetic UUIDs/content; never send test traffic to production or load real credentials. Verify generation emission, per-observation session/user propagation, token counts, isolation between conversations and calls without context, and optional disabled behavior. CI and Docker must use the same backend/uv.lock. The default transport is checked against a stubbed HTTP send: endpoint, ingestion header, gzip and a decodable OTLP payload.

## Neon 2.0.0 pilot

Change-specific risk map (R1–R7, ratings proposed, pending owner confirmation): `docs/superpowers/plans/2026-12-30-neon-pilot-2.0.0.md`. Highest risks: Google-only sign-in failing, forged or unverified tokens bypassing the approval gate, account deletion leaving a Neon Auth login (GDPR), and file download links that fail or never expire. Sign tokens in tests with a real Ed25519 key served from a local JWKS; mock only the HTTP transport to Neon, never the verifier. Use synthetic data; never load real Neon credentials in tests.

## File previews and lazy page loading (audit C6, C7, D3)

Ratings proposed, pending owner confirmation.

| User/business scenario | Impact | Likelihood | Required tests | Source |
| --- | --- | --- | --- | --- |
| A teacher sees another account's preview or file, also from the browser cache after switching accounts | High | Medium | Foreign account with a cached validator gets 404, storage untouched (`tests/test_file_delivery.py`) | Audit C6, AGENTS privacy rule |
| A large or hostile image exhausts backend memory | High | Medium | Non-image, SVG and oversized image refused (same file); at most two originals held at once (same file) | Audit C6, Render single process |
| Download arrives truncated or renamed | High | Low | Byte-exact, chunked download with length and filename | Existing download contract |
| A page fails to load after a deploy and the app goes blank | Medium | Medium | Aborted chunk shows retry, menu keeps working (`frontend/tests/navigation.browser.cjs`) | Audit C7 |
| Library breaks while frontend and backend versions differ | Medium | Medium | Missing preview route shows an icon, original still opens (same browser test) | Separate Vercel/Render deploys |

Previews are built on request and not stored, so file deletion and account erasure need no extra cleanup. The browser keeps them privately and revalidates each use.

D3 (typing in a long thread) was measured with a React profiling build and mocked API: median/p95 per keystroke 1.7/2.7 ms at 500 messages, 4.4/6.4 ms with 4x CPU throttling. No change made; re-measure if message rendering gets heavier (for example Markdown).
