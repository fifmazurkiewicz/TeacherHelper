## REV-001 — HTTP client logging

- Finding [implementation review](implementation-review.md#rev-001)
- Severity high, security/privacy impact
- Decision **Fix now**. Backend owner. Raw HTTP diagnostics could bypass the adapter. Raise the log threshold at API startup.
- Status verified
- Follow-up [A5](../progress.md), [transport regression](../evidence.md)
