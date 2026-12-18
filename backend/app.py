"""
FastAPI application entry point.

Run (development):
    uvicorn backend.app:app --reload          (from the project folder)
or  python -m backend.app

What starts:
  * REST API under /api/...      (see README "API documentation", or /docs)
  * SSE stream at /api/events/stream
  * the frontend (HTML/CSS/JS) served from /frontend at /
  * the monitoring engine in a background thread (RUN_MONITOR_IN_PROCESS=true)
"""
from __future__ import annotations

import logging
import logging.handlers
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import DATA_DIR, FRONTEND_DIR, config
from .database import init_db
from .routes import alerts, market, stocks, system, user


def setup_logging() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    if any(getattr(h, "_isa", False) for h in root.handlers):
        return
    root.setLevel(config.log_level.upper())
    for h in (logging.StreamHandler(),
              logging.handlers.RotatingFileHandler(DATA_DIR / "app.log", maxBytes=5_000_000, backupCount=3,
                                                   encoding="utf-8")):
        h.setFormatter(fmt)
        h._isa = True  # type: ignore[attr-defined]
        root.addHandler(h)
    logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    setup_logging()
    log = logging.getLogger("backend")
    init_db()
    from .services.stock_monitor import monitor
    if not config.app_password:
        log.warning("APP_PASSWORD is not set - the website has NO login. Only run it on localhost like this.")
    if config.run_monitor_in_process:
        monitor.start()
    else:
        log.info("RUN_MONITOR_IN_PROCESS=false - start the worker with: python -m backend.workers.monitor_worker")
    yield
    if config.run_monitor_in_process:
        monitor.stop()


app = FastAPI(title="Indian Stock Market Tracker & Smart Price Alerts", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    if not request.url.path.startswith(("/docs", "/redoc", "/openapi")):
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "font-src 'self'; connect-src 'self'; media-src 'self' data: blob:; frame-ancestors 'none'")
    if request.url.path.endswith((".html", "/")) or request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    elif request.url.path.endswith((".css", ".js", ".webmanifest")):
        # Without this, phones keep using old CSS/JS after an update. "no-cache" means:
        # keep a copy, but ask the server each time; an unchanged file costs a tiny 304 answer.
        resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


@app.exception_handler(RequestValidationError)
async def validation_handler(_request: Request, exc: RequestValidationError):
    msgs = []
    for e in exc.errors():
        loc = ".".join(str(p) for p in e.get("loc", []) if p not in ("body", "query"))
        msg = str(e.get("msg", "")).replace("Value error, ", "")
        msgs.append(f"{loc}: {msg}" if loc else msg)
    return JSONResponse(status_code=422, content={"detail": "; ".join(msgs)})


for r in (system.router, market.router, stocks.router, alerts.router, user.router):
    app.include_router(r)

# Frontend last, so /api/* wins. html=True serves index.html at "/".
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")


if __name__ == "__main__":  # pragma: no cover
    import uvicorn
    uvicorn.run("backend.app:app", host=config.host, port=config.port, reload=False)
