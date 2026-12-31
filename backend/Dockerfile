FROM ghcr.io/astral-sh/uv:0.12.17 AS uv
FROM python:3.11-slim AS build
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-cache

FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates libpq5 curl fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app/backend
COPY --from=build /app/backend/.venv .venv
ENV PATH="/app/backend/.venv/bin:$PATH"
COPY backend/teacher_helper/ teacher_helper/
COPY backend/migrations/ migrations/
COPY backend/alembic.ini .
COPY --chmod=755 backend/entrypoint.sh /entrypoint.sh

EXPOSE 8080
ENTRYPOINT ["/entrypoint.sh"]
