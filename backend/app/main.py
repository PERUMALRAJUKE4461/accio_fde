"""FastAPI app factory: health check, API routers, and the built React SPA - one service, one URL."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from app.api import chat, ops
from app.api import eval as eval_api
from app.config import Settings, get_settings
from app.db import check_db
from app.ingestion import webhook
from app.logging import RequestIdMiddleware, configure_logging
from app.tms.registry import TMSClientFactory

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # One TMS factory (shared connection pool + per-key limiters) for the process lifetime.
        app.state.tms_factory = TMSClientFactory(settings)
        try:
            yield
        finally:
            await app.state.tms_factory.aclose()

    app = FastAPI(title="Dellivery NDR Rescue", version=settings.app_version, lifespan=lifespan)
    app.add_middleware(RequestIdMiddleware)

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

    app.include_router(ops.router)
    app.include_router(chat.router)
    app.include_router(webhook.router)
    if settings.enable_eval_hooks:
        # Not mounted at all otherwise: the routes don't exist (404), not merely "forbidden".
        app.include_router(eval_api.router)
        log.info("eval hooks enabled")

    # Must be registered LAST: it's a catch-all and routes match in order.
    app.include_router(_spa_router(settings.frontend_dist_dir))
    return app


def get_tms_factory(request: Request) -> TMSClientFactory:
    """FastAPI dependency: the process-wide TMS client factory."""
    return request.app.state.tms_factory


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
