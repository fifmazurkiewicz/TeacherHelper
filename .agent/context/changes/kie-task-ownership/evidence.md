# Verification
164 backend tests passed including 17 KIE cases. Ruff clean. Alembic has one head 018_kie_tasks. Local PostgreSQL ran upgrade 018 on the relevant tables without pgvector. No live services. Timestamp tests failed on the original code. Both review regressions failed before corrections.

| Test | Expected behavior | Regression | Change that breaks it |
|---|---|---|---|
| signed_timestamp_window | ±300 s inclusive | stale/future accepted | omit time check |
| untrusted_destination | reject before network | arbitrary requests | allow suffix matching or credentials |
| redirect | stop at 302 | untrusted second hop | enable redirects |
| auth_required | 503 disabled, 401 invalid | unsigned work | bypass missing secret or task binding |
| submission_survives_failed_poll_and_import_is_scoped | only owner can recover, duplicate counted once per request | lost receipt, cross-account copy, duplicate or unmetered import | share chat transaction, remove owner filter, lock or commit |
| atomic_separation | early 503, one pair despite concurrent callbacks, cleanup and retry after interruption | lost delivery, forged URL or partial pair | accept unknown ID, trust body, remove lock or cleanup |
| mismatched_record_never_downloads | reject wrong provider ID | unrelated recording | remove ID check |
| disabled_callback_prevents_paid_separation | reject before submission | charge with disabled delivery | remove configuration guard |
