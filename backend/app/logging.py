"""Structured JSON logging + request-id propagation + PII-masking filter hook.

Note: this module is app.logging; inside it, `import logging` still resolves to the
standard library because the app is always imported as a package (absolute imports).
"""

import json
import logging
import time
import uuid
from contextvars import ContextVar

from starlette.types import ASGIApp, Message, Receive, Scope, Send

# ContextVar (not a global) so concurrent async requests each see their own id.
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")


class JsonFormatter(logging.Formatter):
    converter = time.gmtime  # log timestamps in UTC, same as the DB; IST is only for business dates

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%SZ"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        # Structured fields passed via logger.info("...", extra={"fields": {...}}).
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            payload.update(fields)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class PIIMaskingFilter(logging.Filter):
    """Mask phones, emails and pincodes in every record before it is formatted.

    Legal: no customer phone numbers in third-party logs (log drains are third parties). The
    message, its %-args and the structured `fields` are all masked.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        from app.safety.pii import mask_obj, mask_text  # lazy: app.safety imports app.agent

        if isinstance(record.msg, str):
            record.msg = mask_text(record.msg)
        if isinstance(record.args, dict):
            record.args = mask_obj(record.args)
        elif isinstance(record.args, tuple):
            record.args = tuple(mask_text(a) if isinstance(a, str) else a for a in record.args)
        fields = getattr(record, "fields", None)
        if isinstance(fields, dict):
            record.fields = mask_obj(fields)
        return True


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.addFilter(PIIMaskingFilter())
    root = logging.getLogger()
    root.handlers = [handler]  # replace, so repeated app creation (tests) doesn't duplicate lines
    root.setLevel(level.upper())
    # Route uvicorn's loggers through our JSON handler; drop its access log (we log our own).
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    logging.getLogger("uvicorn.access").disabled = True
    # httpx logs every request URL at INFO; TMS URLs carry AWBs and pincodes, and our own
    # tms_request log already records each call (masked).
    logging.getLogger("httpx").setLevel(logging.WARNING)


class RequestIdMiddleware:
    """Pure ASGI middleware: accept/generate X-Request-ID, expose it in logs and the response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.log = logging.getLogger("app.request")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = dict(scope["headers"]).get(b"x-request-id", b"").decode()[:64]
        rid = incoming or uuid.uuid4().hex
        token = request_id_var.set(rid)
        start = time.perf_counter()
        status = 500

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", []).append((b"x-request-id", rid.encode()))
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            # Log path only, never the query string (it could carry tokens or PII).
            self.log.info(
                "request",
                extra={
                    "fields": {
                        "method": scope["method"],
                        "path": scope["path"],
                        "status": status,
                        "ms": round((time.perf_counter() - start) * 1000, 1),
                    }
                },
            )
            request_id_var.reset(token)
