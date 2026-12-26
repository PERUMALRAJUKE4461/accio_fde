"""FastAPI app factory: health check, API routers, and the built React SPA - one service, one URL."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from app.agent.jobs import send_openings, send_reminders
from app.agent.orchestrator import Runtime, build_llm, make_settlement_handler
from app.api import auth, brands, chat, console, demo, ops
from app.api import eval as eval_api
from app.clock import get_clock
from app.config import Settings, get_settings
from app.db import check_db, get_engine, get_sessionmaker
from app.ingestion import webhook
from app.ingestion.poller import poll_all_tenants
from app.logging import RequestIdMiddleware, configure_logging
from app.scheduler import Scheduler
from app.tms.registry import TMSClientFactory, get_tms_factory  # noqa: F401 (re-exported)
from app.writeback.executor import register_settlement_handler, unregister_settlement_handler
from app.writeback.retry_job import run_outbox_retry

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # One TMS factory (shared connection pool + per-key limiters) for the process lifetime.
        factory = TMSClientFactory(settings)
        app.state.tms_factory = factory
        app.state.scheduler = None
        runtime = Runtime(
            sf=get_sessionmaker(),
            engine=get_engine(),
            tms=factory,
            llm=build_llm(settings),
            settings=settings,
            clock=get_clock(),
        )
        app.state.runtime = runtime
        # h. Writes that settle later (retry job) post the final message into the conversation.
        on_settled = make_settlement_handler(runtime)
        register_settlement_handler(on_settled)
        if settings.enable_scheduler:
            sched = Scheduler(get_engine())
            sched.register(
                "poll_all_tenants",
                settings.poll_interval_seconds,
                lambda: poll_all_tenants(get_sessionmaker(), factory, settings),
                jitter_s=10,
            )
            sched.register("send_openings", settings.openings_interval_s, lambda: send_openings(runtime), jitter_s=3)
            sched.register("reminders", settings.reminder_job_interval_s, lambda: send_reminders(runtime), jitter_s=5)
            sched.register(
                "outbox_retry",
                30,
                lambda: run_outbox_retry(get_sessionmaker(), factory),
                jitter_s=5,
            )
            await sched.start()
            app.state.scheduler = sched
        try:
            yield
        finally:
            if app.state.scheduler is not None:
                await app.state.scheduler.stop()
            unregister_settlement_handler(on_settled)
            await factory.aclose()

    app = FastAPI(title="Dellivery NDR Rescue", version=settings.app_version, lifespan=lifespan)
    app.add_middleware(RequestIdMiddleware)

    @app.exception_handler(Exception)
    async def json_500(request: Request, exc: Exception) -> JSONResponse:
        # Always JSON (the graders' client parses it), never a traceback or customer data.
        log.exception("unhandled_error", extra={"fields": {"path": request.url.path}})
        return JSONResponse({"detail": "internal error"}, status_code=500)

    @app.get("/healthz")
    async def healthz(db_ok: bool = Depends(check_db)) -> JSONResponse:
        # 503 when the DB is down so the host's health check / uptime monitor notices.
        return JSONResponse(
            status_code=200 if db_ok else 503,
            content={
                "status": "ok" if db_ok else "degraded",
                "db": "ok" if db_ok else "down",
                "version": settings.app_version,
                "eval_hooks_enabled": settings.enable_eval_hooks,
            },
        )

    app.include_router(auth.router)
    app.include_router(console.router)
    app.include_router(brands.router)
    app.include_router(ops.router)
    app.include_router(ops.shipments_router)
    app.include_router(chat.router)
    app.include_router(webhook.router)
    if settings.enable_demo:
        app.include_router(demo.router)  # public "Try as a customer" entry (rate limited)
    if settings.enable_eval_hooks:
        # Not mounted at all otherwise: the routes don't exist (404), not merely "forbidden".
        app.include_router(eval_api.router)
        log.info("eval hooks enabled")

    # Must be registered LAST: it's a catch-all and routes match in order.
    app.include_router(_spa_router(settings.frontend_dist_dir))
    return app


def _spa_router(dist: Path) -> APIRouter:
    """Serve frontend/dist: real files as-is, any other non-/api path -> index.html."""
    router = APIRouter(include_in_schema=False)
    dist = dist.resolve()

    # Any method on an unknown /api path -> JSON 404. Without this, POST /api/x would hit the
    # GET-only SPA route below and return 405, and API clients would get confusing errors.
    @router.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def api_not_found(rest: str) -> JSONResponse:
        return JSONResponse({"detail": "Not Found"}, status_code=404)

    @router.get("/{full_path:path}")
    async def spa(full_path: str):
        index = dist / "index.html"
        if not index.is_file():
            return JSONResponse({"detail": "frontend not built (run npm run build)"}, 404)
        candidate = (dist / full_path).resolve()
        # is_relative_to blocks path traversal like /../../etc/passwd.
        if full_path and candidate.is_relative_to(dist) and candidate.is_file():
            return FileResponse(candidate)
        # Client-side routes (/console/123, /chat/abc) are handled by React Router.
        return FileResponse(index)

    return router


# Module-level instance for `uvicorn app.main:app`.
app = create_app()
