# Local regression checks

| Check | Result | Regression caught | Example change that fails |
| --- | --- | --- | --- |
| Compare names and versions with 8d91d6f poetry.lock | 77/77 matched | Dependency drift | Upgrade pypdf |
| Compare sorted uv pip freeze in offline image with Poetry main group excluding Windows colorama | 70/70 matched | Extra development dependencies | Remove --no-dev |
| Offline app import, Uvicorn version and Alembic heads | Passed, one head 017_user_approval_notification | Incomplete image | Omit migrations |
| Check final image for gcc, uv, pytest, tests and local env file | Absent | Build tools or worktree copied | Copy local backend tree including dev venv |
| uv run pytest | 147 passed, one Alembic deprecation warning | Source package unavailable | Removing pytest pythonpath caused 22 collection errors |

uv lock --check, uv sync --locked, uv run ruff check . and docker build passed.
The freeze check added only the uv binary in a separate verification layer.
No live database migrations or remote service checks.
