"""Auth, health, system status, maintenance actions and the live event stream (SSE)."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import config
from ..database import SessionLocal, get_db
from ..models import Alert, AppEvent, Stock, WorkerHeartbeat, get_state, utcnow
from ..schemas import LoginIn, SimulatePriceIn
from ..security import (
    COOKIE_NAME, SESSION_DAYS, auth_enabled, check_password, is_authenticated, make_session_token,
    SETUP_MESSAGE, record_failure, require_auth, setup_required, too_many_failures,
)
from ..services.market_data.base import StockRef
from ..services.market_data.registry import get_provider_instance
from ..services.quote_service import iso, market_data
from ..services.universe import sync_universe

router = APIRouter(tags=["system"])


# ------------------------------------------------------------------ auth
@router.get("/api/auth/status")
def auth_status(request: Request):
    return {"auth_enabled": auth_enabled(), "authenticated": is_authenticated(request) and not setup_required(),
            "setup_required": setup_required(), "setup_message": SETUP_MESSAGE if setup_required() else None}


@router.post("/api/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    if setup_required():
        raise HTTPException(503, SETUP_MESSAGE)
    if not auth_enabled():
        return {"ok": True, "auth_enabled": False}
    if too_many_failures(ip):
        raise HTTPException(429, "Too many failed attempts - wait 5 minutes")
    if not check_password(body.password):
        record_failure(ip)
        raise HTTPException(401, "Wrong password")
    response.set_cookie(COOKIE_NAME, make_session_token(), max_age=SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=config.cookie_secure)
    return {"ok": True}


@router.post("/api/auth/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE_NAME)
    return {"ok": True}


# ------------------------------------------------------------------ health
def _monitor_health(db: Session) -> dict:
    hb = db.get(WorkerHeartbeat, "monitor")
    if hb is None:
        return {"running": False, "message": "Monitor has not started yet"}
    age = (utcnow() - hb.last_beat).total_seconds()
    ok = age < 120
    return {"running": ok, "last_beat": iso(hb.last_beat), "seconds_since_beat": int(age), "cycles": hb.cycles,
            "started_at": iso(hb.started_at), "last_cycle_ms": hb.last_cycle_ms, "last_error": hb.last_error,
            "owner": hb.owner, "info": hb.info,
            "message": "Running" if ok else f"No heartbeat for {int(age)}s - monitor is DOWN"}


@router.get("/api/health")
def health(db: Session = Depends(get_db)):
    """Public, minimal: use with an uptime checker (e.g. UptimeRobot) to get told if monitoring stops."""
    m = _monitor_health(db)
    return Response(content=json.dumps({"status": "ok" if m["running"] else "degraded", "monitor_running": m["running"],
                                        "seconds_since_beat": m.get("seconds_since_beat")}),
                    media_type="application/json", status_code=200 if m["running"] else 503)


@router.get("/api/system/status", dependencies=[Depends(require_auth)])
def system_status(db: Session = Depends(get_db)):
    from ..services.market_data.nse_public import bse_client, nse_client
    return {
        "monitor": _monitor_health(db),
        "market_status": market_data.market_status(db),
        "provider": market_data.provider_overview(db),
        "universe": {"count": db.scalar(select(func.count()).select_from(Stock).where(Stock.is_active.is_(True))),
                     "seed_rows": db.scalar(select(func.count()).select_from(Stock).where(Stock.source == "seed")),
                     "last_sync": get_state(db, "universe_sync")},
        "snapshot": get_state(db, "snapshot"), "bhavcopy": get_state(db, "bhavcopy"),
        "alerts": dict(db.execute(select(Alert.status, func.count()).group_by(Alert.status)).all()),
        "http_clients": {"nse": nse_client().circuit_state(), "bse": bse_client().circuit_state()},
        "integrations": config.configured_integrations(),
        "auth_enabled": auth_enabled(),
        "server_time": iso(utcnow()),
    }


@router.post("/api/system/sync-universe", dependencies=[Depends(require_auth)])
def sync_now(db: Session = Depends(get_db)):
    rep = sync_universe(db)
    return {k: v for k, v in rep.items() if k != "seen_ids"}


@router.post("/api/system/refresh-snapshot", dependencies=[Depends(require_auth)])
def refresh_snapshot(db: Session = Depends(get_db)):
    res = market_data.refresh_snapshot(db)
    if not res.get("count"):
        try:
            res["bhavcopy"] = market_data.load_bhavcopy(db)
        except Exception as e:  # noqa: BLE001
            res["bhavcopy_error"] = str(e)
    return res


@router.post("/api/system/simulate-price", dependencies=[Depends(require_auth)])
def simulate_price(body: SimulatePriceIn, db: Session = Depends(get_db)):
    """TEST MODE ONLY: force a simulated price to test an alert end-to-end."""
    if not market_data.is_simulated(db):
        raise HTTPException(400, "Only available when the data provider is 'simulated' (Settings → Data provider)")
    s = db.get(Stock, body.stock_id)
    if s is None:
        raise HTTPException(404, "Stock not found")
    sim = get_provider_instance("simulated")
    ref = StockRef.from_model(s)
    if body.price is None:
        sim.clear_override(ref, body.exchange)
    else:
        sim.set_price(ref, body.exchange, body.price)
    market_data.clear_cache()
    from ..services.stock_monitor import monitor
    monitor.wake()
    return {"ok": True, "stock_id": s.id, "exchange": body.exchange, "price": body.price}


@router.get("/api/system/diagnostics", dependencies=[Depends(require_auth)])
def diagnostics(symbol: str = "RELIANCE", db: Session = Depends(get_db)):
    """Shows the RAW response of the active provider for one symbol - use it to
    check the data source on your own machine."""
    s = db.scalar(select(Stock).where(Stock.nse_symbol == symbol.upper()))
    ref = StockRef.from_model(s) if s else StockRef(stock_id=0, nse_symbol=symbol.upper())
    out = {}
    for prov in market_data.chain(db):
        out[prov.name] = prov.diagnostics(ref)
    return out


# ------------------------------------------------------------------ Server-Sent Events
def _fetch_events(after_id: int, limit: int = 100) -> list[AppEvent]:
    with SessionLocal() as db:
        return list(db.scalars(select(AppEvent).where(AppEvent.id > after_id).order_by(AppEvent.id).limit(limit)))


def _latest_event_id() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.max(AppEvent.id))) or 0


@router.get("/api/events/stream", dependencies=[Depends(require_auth)])
async def event_stream(request: Request):
    """Real-time push to the browser: alert triggers, acknowledgements, prices,
    monitor heartbeats. The browser reconnects automatically (EventSource)."""
    last = request.headers.get("last-event-id")
    after = int(last) if last and last.isdigit() else await run_in_threadpool(_latest_event_id)
    # On a reconnect, replay at most the last 10 minutes so stale alarms don't ring.
    cutoff = utcnow() - timedelta(minutes=10)

    async def gen():
        nonlocal after
        yield "retry: 3000\n\n"
        idle = 0
        while True:
            if await request.is_disconnected():
                break
            events = await run_in_threadpool(_fetch_events, after)
            for ev in events:
                after = ev.id
                if ev.created_at < cutoff:
                    continue
                data = json.dumps({**(ev.payload or {}), "_event_id": ev.id, "_at": iso(ev.created_at)})
                yield f"id: {ev.id}\nevent: {ev.type}\ndata: {data}\n\n"
            idle = 0 if events else idle + 1
            if idle and idle % 15 == 0:
                yield ": keep-alive\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
