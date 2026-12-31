## REV-001 — Earlier files

- Finding: [review](implementation-review.md#high)
- Severity: High
- Impact: Earlier files
- Decision: Fix now
- Owner: backend
- Rationale: Stop the tool loop on denial
- Status: verified
- Follow-up: [step 2](../progress.md)
- Evidence: [second_denial_preserves_first_file](../evidence.md)

## REV-002 — SQL disclosure

- Finding: [review](implementation-review.md#medium)
- Severity: Medium
- Impact: SQL disclosure
- Decision: Fix now
- Owner: backend
- Rationale: Map transaction failures to a safe error
- Status: verified
- Follow-up: [step 2](../progress.md)
- Evidence: [failed_accounting_keeps_accepted_task_private_and_reserved](../evidence.md)

## REV-003 — KIE ownership

- Finding: [review](implementation-review.md#medium)
- Severity: Medium
- Impact: KIE ownership
- Decision: Fix now
- Owner: backend
- Rationale: Persist accepted task before settlement
- Status: verified
- Follow-up: [step 2](../progress.md)
- Evidence: [failed_accounting_keeps_accepted_task_private_and_reserved](../evidence.md)
