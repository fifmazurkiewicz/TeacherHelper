## REV-001 — duplicate import
- Finding: [medium](implementation-review.md#medium)
- Impact: rate limit bypass on repeated imports
- Decision: Fix now
- Owner: backend
- Rationale: Provider reads count even when the file exists.
- Status: verified
- Follow-up: [commit the rate event](../progress.md)
- Evidence: [two persisted events](../evidence.md)

## REV-002 — early delivery
- Finding: [medium](implementation-review.md#medium)
- Impact: missing audio
- Decision: Fix now
- Owner: backend
- Rationale: A callback may race registration.
- Status: verified
- Follow-up: [503 with Retry-After](../progress.md)
- Evidence: [early and repeated delivery](../evidence.md)
