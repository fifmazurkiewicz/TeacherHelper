# A5 verification

Local backend pytest 175 passed (one existing Alembic deprecation warning), Ruff check passed. The sandbox prevented initdb on the first attempt. The full run used temporary local PostgreSQL. Provider and webhook traffic used doubles. No live monitoring or hosted services.

| Test | Behavior | Regression | Breaking change |
| --- | --- | --- | --- |
| test_openrouter_private_failure | HTTP, embedded error, malformed JSON/usage, timeout and transport failures yield safe metadata | Private body, keys or exception in log or traceback | Restore response interpolation (7 cases red before patch) |
| test_poll_hides_legacy_errors | Owner sees fixed message or existing stale guidance | Historical disclosure | Return job.error verbatim (red before patch) |
| test_chat_job_persists_failure_even_if_reporter_fails | SQL update, incident row, report, logs and webhook stay safe and failure commits | Unknown error leaks or monitor outage interrupts persistence | Deliberately logged exc, saw sentinel test fail, restored and reran |
| test_http_diagnostics_do_not_log_private_metadata | HTTPX transport hides URL and reason, HTTPcore debug stays off | Library logs bypass adapter | Default INFO reproduced both leaks before threshold fix |
| test_openrouter_success_keeps_tool_calls_and_usage | Valid completion retains content, calls and usage | Parser breaks success | Drop tool calls |
