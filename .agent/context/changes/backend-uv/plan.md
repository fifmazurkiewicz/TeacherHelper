# Backend dependency migration (E1, D4)

Use PEP 621 and a shared uv.lock for CI, local development and the Render build. Preserve the Poetry versions. Run the application from its source directory as in the original container. The final image needs the environment and sources, while rebuilding dependencies requires uv in the build stage. Keep the existing migration and server startup order.

| Failure | Impact | Likelihood | Source | Check |
| --- | --- | --- | --- | --- |
| Different runtime packages break API access | High | Medium | E1, previous independent requirements ranges | Compare both locks and Linux freeze, run backend suite |
| Deployment cannot import the app or run migrations | High | Medium | D4, backend/entrypoint.sh | Offline image imports, Alembic heads and Uvicorn |
| Local credentials or dev packages enter the image | High | Low | AGENTS.md, previous broad COPY | Restrict build inputs, inspect runtime with local dev environment present |
