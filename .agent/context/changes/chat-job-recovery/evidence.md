# B1 verification
Local PostgreSQL via initdb and private Unix socket, synthetic provider. Backend pytest 179 passed (one existing Alembic deprecation warning), Ruff clean. Disabling the completion guard produced a persisted answer in the expired case and failed the test. Restored before full suite.

|Test in test_chat_job_recovery.py|Outcome|Regression|Breaking change|
|---|---|---|---|
|restart_then_polling_alone_releases_conversation[pending-6]|Pending survives 4 min, expires by sweep at 6|Blocked conversation after interrupted dispatch|Remove periodic sweep|
|restart_then_polling_alone_releases_conversation[running-16]|Running survives 14 min, expires by sweep at 16|Lost worker blocks polling|Remove running expiry|
|generation_racing_reaper[False]|Only owner runs once, heartbeat protects answer|False timeout or duplicate billing|Disable heartbeat or claim guard|
|generation_racing_reaper[True]|Expired job has no answer, retains one charge|Late reply or lost usage|Ignore conditional update or roll back usage with answer|
