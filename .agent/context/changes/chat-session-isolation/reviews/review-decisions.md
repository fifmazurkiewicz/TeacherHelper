## REV-001 — slow account validation
- Finding: [polling](implementation-review.md#high)
- Severity: high
- Impact: users can remain on the loading screen during a cold start.
- Decision: Fix now
- Owner: frontend
- Rationale: a timer should not interrupt an active check.
- Status: verified
- Follow-up: [skip overlapping ticks](../progress.md)
- Evidence: [Chromium polling tick](../evidence.md)

## REV-002 — delayed logout
- Finding: [late validation](implementation-review.md#medium)
- Severity: medium
- Impact: a late account response can recreate a private draft.
- Decision: Fix now
- Owner: frontend
- Rationale: end the local session before waiting for the SDK.
- Status: verified
- Follow-up: [ignore retired session responses](../progress.md)
- Evidence: [Chromium delayed logout](../evidence.md)
