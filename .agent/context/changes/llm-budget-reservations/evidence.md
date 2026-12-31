# Local evidence
Backend Ruff and diff checks clean. 193 passed, one existing Alembic path_separator warning. One head 019_llm_budget, upgrade exercised against local PostgreSQL on synthetic prerequisite tables. No full production migration, live providers or load tests. Removing holds from the aggregate let both providers wait and both concurrent cases timed out. Restored before full suite. Gitleaks v8.28.0 clean on staged implementation. Archify workflow for a88ba4e passed validate, deliver, check and browser-check. No manual visual review.

|Test|Outcome|Regression|Breaking change|
|---|---|---|---|
|last_allowance_has_one_winner[False]|One generation on one account|Concurrent overspend|Ignore pending holds|
|last_allowance_has_one_winner[True]|Site cap applies to two unlimited users|Cross-account overspend|Skip site check for zero custom limit|
|interrupted_provider_releases_budget[TimeoutError]|Next generation fits|Stuck funds|Remove release on error|
|interrupted_provider_releases_budget[CancelledError]|Cancelled work frees funds|Cancellation lockout|Catch only Exception without finally|
|settlement_blocks_direct_bypass_after_output_rollback[None]|Estimate survives rollback|Free unpriced work|Keep NULL cost|
|settlement_blocks_direct_bypass_after_output_rollback[-1]|No account credit|Negative charge|Trust signed amounts|
|settlement_blocks_direct_bypass_after_output_rollback[nan]|Finite estimate|Invalid total|Drop finite check|
|settlement_blocks_direct_bypass_after_output_rollback[0.08]|Full cost blocks direct intent|Clipped bill or bypass|Cap settlement at estimate or skip direct check|
|each_slide_needs_headroom|Two images fit and third stops|Batch overspend|Reserve once per presentation|
|previous_month_and_dry_run_do_not_consume_allowance|Local simulation and zero-price request|Stale charge or paid preview|Reuse old holds or live client|
|invalid_estimate_refused_before_call|Zero estimate denied|Unpriced bypass|Accept zero reservation|
|second_denial_preserves_first_file|First SFX kept|Lost earlier file|Propagate denial out of tool loop|
|budget_denial_is_not_a_provider_incident|Clear job outcome without incident|False alarm|Generic exception handling|
|failed_accounting_keeps_accepted_task_private_and_reserved|Owner and hold survive, safe error|Lost receipt or SQL leak|Settle first or expose DB exception|

Archify candidate 450247a2, generated 1382986d. Trimmed spaces on 15 blank lines for git diff --check. Artifact 0870f656 passed standalone check and browser-check again without sidecars.
