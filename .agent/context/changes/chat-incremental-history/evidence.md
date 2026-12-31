# C5/C8 verification
Local PostgreSQL via initdb, synthetic models and HTTP. Ruff clean, backend pytest 229 passed. Frontend lint and build, test:chat 11 passed, both mocked browser scripts passed (chat.browser.cjs, chat-history.browser.cjs; Chromium from the local Playwright cache).

|Test|Outcome|Regression|Breaking change|
|---|---|---|---|
|message_pages_cover_the_thread_once_and_keep_the_old_contract|Pages join without gaps; foreign cursor 400, foreign thread 404|Leak, lost rows|Drop owner or cursor check, drop id tie-break|
|conversation_pages_are_stable_and_owned|Pages equal the full list|Skipped or foreign conversation|Order by updated_at only|
|summary_continues_from_saved_point_without_holding_a_connection|Only new rows summarised; zero checked-out connections|Gap or repeat in context, held pool|Remove commit or offset|
|saved_thread_ignores_client_history_and_does_not_store_it|Model sees saved rows; job has no history|Quadratic storage, stale context|Trust client history|
|llm_client_reuses_one_connection_pool_until_shutdown|One client, closed|Client per call|Restore per-call client|
|separation_waits_without_a_connection_and_rechecks_the_file|404 when file deleted during the wait|Held pool, stale ownership|Remove commit or re-read|
|chat.check.mjs (3 new)|Merge, catch-up, list refresh|Duplicates or endless loop against old API|Append without id merge|
|chat-history.browser.cjs|Older pages, new-turn-only POST, after=cursor|Full history resent|Send history again|
