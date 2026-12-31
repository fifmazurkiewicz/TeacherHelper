# Review decisions · step 9

## REV-001 — PDF decompression unbounded (incl. damaged Flate, LZW, RunLength)

- Finding: [review](implementation-review.md#high)
- Severity: High
- Impact: PDF decompression unbounded (incl. damaged Flate, LZW, RunLength)
- Decision: Fix now
- Owner: backend
- Rationale: Required by B3, B4 or C4
- Status: verified
- Follow-up: [plan](../plan.md)
- Evidence: pdf_stream_bomb, pdf_expansion_budget

## REV-002 — Office limit bypass by part name or forged size

- Finding: [review](implementation-review.md#high)
- Severity: High
- Impact: Office limit bypass by part name or forged size
- Decision: Fix now
- Owner: backend
- Rationale: Required by B3, B4 or C4
- Status: verified
- Follow-up: [plan](../plan.md)
- Evidence: office_limit_ignores_names

## REV-003 — Malformed multipart returned 500

- Finding: [review](implementation-review.md#medium)
- Severity: Medium
- Impact: Malformed multipart returned 500
- Decision: Fix now
- Owner: backend
- Rationale: Required by B3, B4 or C4
- Status: verified
- Follow-up: [plan](../plan.md)
- Evidence: malformed_multipart

## REV-004 — Account erasure skipped queued objects

- Finding: [review](implementation-review.md#medium)
- Severity: Medium
- Impact: Account erasure skipped queued objects
- Decision: Fix now
- Owner: backend
- Rationale: Required by B3, B4 or C4
- Status: verified
- Follow-up: [plan](../plan.md)
- Evidence: account_deletion_also_erases

## REV-005 — Archives compressed on the event loop

- Finding: [review](implementation-review.md#medium)
- Severity: Medium
- Impact: Archives compressed on the event loop
- Decision: Fix now
- Owner: backend
- Rationale: Required by B3, B4 or C4
- Status: verified
- Follow-up: [plan](../plan.md)
- Evidence: full suite

## REV-006 — PostgreSQL tests skipped in CI

- Finding: [review](implementation-review.md#medium)
- Severity: Medium
- Impact: PostgreSQL tests skipped in CI
- Decision: Fix now
- Owner: backend
- Rationale: Required by B3, B4 or C4
- Status: implemented, unverified in CI
- Follow-up: [plan](../plan.md)
- Evidence: CI run pending

## REV-007 — defusedxml undeclared, silent cleanup errors, rollback note

- Finding: [review](implementation-review.md#low)
- Severity: Low
- Impact: defusedxml undeclared, silent cleanup errors, rollback note
- Decision: Fix now
- Owner: backend
- Rationale: Required by B3, B4 or C4
- Status: verified
- Follow-up: [plan](../plan.md)
- Evidence: full suite, README

## REV-008 — Download streaming and provider download bounds missing

- Finding: [review](implementation-review.md#medium)
- Severity: Medium
- Impact: Download streaming and provider download bounds missing
- Decision: Fix differently
- Owner: backend
- Rationale: Tracked for audit step 11 (C6) and a follow-up
- Status: deferred, pending owner acceptance
- Follow-up: [plan](../plan.md)
- Evidence: none

## REV-009 — Second pooled connection while staging an object

- Finding: [review](implementation-review.md#low)
- Severity: Low
- Impact: Second pooled connection while staging an object
- Decision: Fix differently
- Owner: backend
- Rationale: Same pattern as B2 reservations; documented as a risk, revisit on pool timeouts
- Status: deferred, pending owner acceptance
- Follow-up: [plan](../plan.md)
- Evidence: none
