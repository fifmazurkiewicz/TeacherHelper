# Evidence · 2026-12-31

- `uv run ruff check .`: clean.
- `uv run pytest`: 223 passed (local PostgreSQL 17, synthetic data, fake providers and storage).
- `uv run alembic heads`: `020_file_cleanup` (one head).
- Archify `finalize` for docs/technical/files: automated gates passed, no visual review.
- Secret scan: not run (gitleaks not installed, no project script); CI runs it.
- Not verified: S3 and Neon pooler behaviour, Render memory limit, pool load, the new CI PATH step.

|Failure scenario|Tests (backend/tests)|
|---|---|
|Oversized request or audio|multipart_limit_stops_input, upload_boundary, audio_stream_limit, malformed_multipart|
|Compressed input exhausts memory|docx_expansion, office_limit_ignores_names, office_package_total, pdf_stream_bomb, pdf_expansion_budget, legacy_filters|
|Rollback or failed write leaves objects|cleanup_skips_uncommitted, interrupted_write, failed_chat_turn, atomic_separation[True]|
|Delete loses a live object or keeps private content|delete_rollback_retry, delete_committing_during_cleanup, parallel_cleanup, delete_all_materials, project_deletion, account_deletion_also_erases|
|Conversion blocks polling|file_workers_allow_polling|
