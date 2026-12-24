"""Ops console auth: a signed session cookie for the browser, HTTP Basic for scripts/curl.

One shared ops password (PLAN §5 M8): no user management in v1. Every mutating request still
says WHO did it via the X-Operator-Name header, which lands on timeline events and operator
messages, so each human action is attributable.
"""

from __future__ import annotations

import hmac
import re

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from itsdangerous import BadSignature, SignatureExpired, TimestampSigner
from pydantic import BaseModel, ConfigDict, Field

from app.api.ratelimit import KeyedRateLimiter
from app.config import Settings, get_settings

COOKIE = "ops_session"
# CSRF: the cookie is SameSite=Strict, so other sites can't make the browser send it at all;
# the custom header is the second lock. A cross-site <form> or <img> can't set custom headers,
# and a cross-site fetch() that tries needs a CORS preflight we never answer. For a same-origin
# SPA that is enough; no CSRF token round-trip needed.
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "dellivery-console"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

_basic = HTTPBasic(auto_error=False)
_login_limiter = KeyedRateLimiter(10)  # per IP per minute: slows password guessing


def _password(settings: Settings) -> str:
    return settings.ops_password.get_secret_value() if settings.ops_password else ""


def _password_ok(settings: Settings, given: str) -> bool:
    expected = _password(settings)
    # No password configured → nobody gets in (fail closed). compare_digest: constant time.
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


def _signer(settings: Settings) -> TimestampSigner | None:
    if not settings.app_secret_key:
        return None
    return TimestampSigner(settings.app_secret_key.get_secret_value(), salt="ops-session")


def _cookie_ok(request: Request, settings: Settings) -> bool:
    value = request.cookies.get(COOKIE)
    signer = _signer(settings)
    if not value or signer is None:
        return False
    try:
        signer.unsign(value, max_age=settings.ops_session_hours * 3600)
    except (BadSignature, SignatureExpired):
        return False
    return True


def require_ops(
    request: Request,
    creds: HTTPBasicCredentials | None = Depends(_basic),
    settings: Settings = Depends(get_settings),
) -> None:
    if _cookie_ok(request, settings):
        if request.method not in _SAFE_METHODS and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"missing {CSRF_HEADER} header")
        return
    # Basic auth isn't sent automatically cross-site by a browser for our SPA, so no CSRF check.
    if (
        creds is not None
        and hmac.compare_digest(creds.username.encode(), b"ops")
        and _password_ok(settings, creds.password)
    ):
        return
    raise HTTPException(status.HTTP_401_UNAUTHORIZED, "ops login required", headers={"WWW-Authenticate": "Basic"})


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def operator_name(x_operator_name: str | None = Header(default=None)) -> str:
    """Free text, max 40 chars, default "ops". Not authentication: attribution only."""
    name = _CONTROL.sub("", x_operator_name or "").strip()[:40]
    return name or "ops"


router = APIRouter(prefix="/api/ops", tags=["auth"])


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=200)


@router.post("/login")
async def login(
    body: LoginRequest, request: Request, response: Response, settings: Settings = Depends(get_settings)
) -> dict:
    _login_limiter.check(request.client.host if request.client else "unknown")
    signer = _signer(settings)
    if signer is None:
        raise HTTPException(503, "console login is not configured (APP_SECRET_KEY)")
    if not _password_ok(settings, body.password):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "wrong password")
    response.set_cookie(
        COOKIE,
        signer.sign("ops").decode(),
        max_age=settings.ops_session_hours * 3600,
        httponly=True,  # JavaScript can't read it (XSS can't steal the session)
        secure=settings.app_base_url.startswith("https://"),  # Secure in prod; local http still works
        samesite="strict",
        path="/",
    )
    return {"ok": True}


@router.post("/logout")
async def logout(response: Response) -> dict:
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/me", dependencies=[Depends(require_ops)])
async def me() -> dict:
    return {"authenticated": True}
