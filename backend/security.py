"""
Simple single-user authentication.

Set APP_PASSWORD in .env. Logging in sets an HttpOnly, signed cookie
(HMAC-SHA256 with SECRET_KEY) valid for 30 days. Every /api route except
login/status/health requires it.

If APP_PASSWORD is empty, auth is disabled - fine on your own laptop
(server bound to 127.0.0.1) but NEVER deploy publicly like that: anyone could
read your alerts and trigger test calls.
"""
from __future__ import annotations

import hashlib
import hmac
import threading
import time

from fastapi import HTTPException, Request

from .config import config

COOKIE_NAME = "isa_session"
SESSION_DAYS = 30
_fail_lock = threading.Lock()
_failures: dict[str, list[float]] = {}


def auth_enabled() -> bool:
    return bool(config.app_password)


def _sign(payload: str) -> str:
    return hmac.new(config.resolved_secret_key().encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_session_token() -> str:
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    return f"{exp}.{_sign(exp)}"


def valid_session_token(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    exp, sig = token.split(".", 1)
    if not exp.isdigit() or int(exp) < time.time():
        return False
    return hmac.compare_digest(sig, _sign(exp))


def check_password(password: str) -> bool:
    return hmac.compare_digest(password.encode(), config.app_password.encode())


def too_many_failures(ip: str) -> bool:
    now = time.time()
    with _fail_lock:
        recent = [t for t in _failures.get(ip, []) if now - t < 300]
        _failures[ip] = recent
        return len(recent) >= 8


def record_failure(ip: str) -> None:
    with _fail_lock:
        _failures.setdefault(ip, []).append(time.time())


def is_authenticated(request: Request) -> bool:
    return (not auth_enabled()) or valid_session_token(request.cookies.get(COOKIE_NAME))


SETUP_MESSAGE = ("This site is on the public internet, so it stays locked until you set a password: "
                 "add a secret named APP_PASSWORD in the hosting settings and restart.")


def setup_required() -> bool:
    """Public deployment without a password: refuse everything instead of running open."""
    return config.require_password and not auth_enabled()


def require_auth(request: Request) -> None:
    """FastAPI dependency for protected routes."""
    if setup_required():
        raise HTTPException(status_code=503, detail=SETUP_MESSAGE)
    if not is_authenticated(request):
        raise HTTPException(status_code=401, detail="Login required")
