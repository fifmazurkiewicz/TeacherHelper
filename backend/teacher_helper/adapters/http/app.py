from __future__ import annotations

import asyncio
import logging
import traceback
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.middleware.base import BaseHTTPMiddleware

from teacher_helper.adapters.http.routes_admin import router as admin_router
from teacher_helper.adapters.http.routes_auth import router as auth_router
from teacher_helper.adapters.http.routes_chat import router as chat_router
from teacher_helper.adapters.http.routes_conversations import router as conversations_router
from teacher_helper.adapters.http.routes_files import router as files_router
from teacher_helper.adapters.http.routes_intent import router as intent_router
from teacher_helper.adapters.http.routes_jobs import router as jobs_router
from teacher_helper.adapters.http.routes_kie import router as kie_webhook_router
from teacher_helper.adapters.http.routes_music_kie import router as music_kie_router
from teacher_helper.adapters.http.routes_privacy import router as privacy_router
from teacher_helper.adapters.http.routes_projects import router as projects_router
from teacher_helper.adapters.http.routes_sound import router as sound_router
from teacher_helper.adapters.http.routes_topics import router as topics_router
from teacher_helper.adapters.http.routes_voice import router as voice_router
from teacher_helper.config import get_settings
from teacher_helper.infrastructure.db.file_cleanup import cleanup_objects
from teacher_helper.infrastructure.db.session import async_session_factory
from teacher_helper.infrastructure.http_client import close_shared_client
from teacher_helper.infrastructure.jobs import reap_stale_running_jobs
from teacher_helper.infrastructure.retention import enforce_operational_retention
from teacher_helper.infrastructure.storage.factory import get_storage
from teacher_helper.use_cases.budget import AccountingError, BudgetExceeded

logger = logging.getLogger(__name__)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):  # type: ignore[override]
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(self), geolocation=()"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        # HSTS tylko przy HTTPS — na http://127.0.0.1 nie wysyłaj (unikniesz dziwnych zachowań w dev)
        if request.url.scheme == "https" and not get_settings().debug:
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        return response


REAP_INTERVAL_SECONDS = 60


async def _reap_jobs() -> None:
    try:
        async with async_session_factory() as session:
            n = await reap_stale_running_jobs(session)
            if n:
                await session.commit()
                logger.info("Marked %s stale job(s) as error", n)
    except Exception:
        logger.error("Job reaper failed")


async def _reaper_loop() -> None:
    while True:
        await asyncio.sleep(REAP_INTERVAL_SECONDS)
        await _reap_jobs()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    stop_retention = asyncio.Event()

    async def retention_loop() -> None:
        interval = get_settings().retention_cleanup_interval_hours * 3600
        while not stop_retention.is_set():
            try:
                async with async_session_factory() as session:
                    removed = await enforce_operational_retention(session)
                    await session.commit()
                    if any(removed.values()):
                        logger.info("Retention cleanup removed %s", removed)
            except Exception:
                logger.exception("Retention cleanup failed")
            try:
                await asyncio.wait_for(stop_retention.wait(), timeout=interval)
            except TimeoutError:
                pass

    async def cleanup_loop() -> None:
        while True:
            try:
                await cleanup_objects(async_session_factory, get_storage())
            except Exception:
                logger.warning("Object cleanup unavailable")
            await asyncio.sleep(30)

    await _reap_jobs()
    cleanup_task = asyncio.create_task(cleanup_loop())
    reaper_task = asyncio.create_task(_reaper_loop())
    retention_task = asyncio.create_task(retention_loop())
    try:
        yield
    finally:
        stop_retention.set()
        reaper_task.cancel()
        cleanup_task.cancel()
        await asyncio.gather(reaper_task, cleanup_task, return_exceptions=True)
        await retention_task
        await close_shared_client()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title=s.app_name,
        version="2.0.0",
        description="TeacherHelper — modularny monolit: auth, projekty, pliki, kontekst, czat z orchestracją modułów (tool calling).",
        docs_url="/docs" if s.openapi_docs else None,
        redoc_url="/redoc" if s.openapi_docs else None,
        lifespan=_lifespan,
        # FastAPI >= 0.142 śledzi żądania przez globalnego providera OpenTelemetry, a tego ustawia
        # Langfuse. Zostaje tylko telemetria, którą mamy świadomie (Langfuse dla LLM, Sentry dla błędów).
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )
    app.add_middleware(SecurityHeadersMiddleware)
    raw_origins = s.cors_origins.strip()
    origins = ["*"] if raw_origins == "*" else [o.strip() for o in raw_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
        max_age=86_400,
    )

    from teacher_helper.infrastructure.text_extract import DocumentTooLarge

    @app.exception_handler(DocumentTooLarge)
    async def _document_limit(request: Request, exc: DocumentTooLarge) -> JSONResponse:
        return JSONResponse(status_code=413, content={"detail": str(exc)})

    @app.exception_handler(AccountingError)
    async def _accounting_error(request: Request, exc: AccountingError) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(BudgetExceeded)
    async def _budget_denied(request: Request, exc: BudgetExceeded) -> JSONResponse:
        return JSONResponse(status_code=429, content={"detail": str(exc)})

    @app.exception_handler(Exception)
    async def _unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "Unhandled %s on %s %s:\n%s",
            type(exc).__name__, request.method, request.url.path,
            traceback.format_exc(),
        )
        return JSONResponse(
            status_code=500,
            content={"detail": f"Internal server error: {exc!s:.300}"},
        )

    app.include_router(kie_webhook_router)
    app.include_router(music_kie_router)
    app.include_router(sound_router)
    app.include_router(auth_router)
    app.include_router(conversations_router)
    app.include_router(projects_router)
    app.include_router(privacy_router)
    app.include_router(topics_router)
    app.include_router(files_router)
    app.include_router(chat_router)
    app.include_router(voice_router)
    app.include_router(admin_router)
    app.include_router(intent_router)
    app.include_router(jobs_router)

    @app.get("/")
    async def root() -> dict[str, str | bool]:
        return {
            "service": s.app_name,
            "health": "/api/health",
            "openapi_docs": s.openapi_docs,
            "docs": "/docs" if s.openapi_docs else "wyłączone — ustaw OPENAPI_DOCS=true w .env",
        }

    @app.get("/api/health")
    async def api_health() -> dict[str, str]:
        return {"status": "ok", "service": "teacher-helper"}

    @app.get("/api/health/ready")
    async def api_health_ready() -> JSONResponse:
        try:
            async with async_session_factory() as session:
                await session.execute(text("SELECT 1"))
            return JSONResponse({"status": "ok", "database": "up"})
        except Exception:
            return JSONResponse({"status": "degraded", "database": "down"}, status_code=503)

    @app.get("/health")
    async def health_legacy() -> dict[str, str]:
        return {"status": "ok"}

    return app
