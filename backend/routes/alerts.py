"""Price alerts: create, edit, pause/resume, reset, delete, trigger history, acknowledge."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import DEFAULT_USER_ID, Alert, AlertTrigger, Quote, Stock, emit_event, utcnow
from ..schemas import AlertIn, AlertUpdate
from ..security import require_auth
from ..services.alert_engine import already_met_warning, compute_target
from ..services.market_data.base import ProviderError
from ..services.notification_service import acknowledge
from ..services.quote_service import market_data
from ..services.stock_monitor import bump_alerts_version, monitor
from .common import alert_to_dict, market_open, trigger_to_dict

router = APIRouter(prefix="/api/alerts", tags=["alerts"], dependencies=[Depends(require_auth)])


def _get(db: Session, alert_id: int) -> Alert:
    a = db.get(Alert, alert_id)
    if a is None or a.user_id != DEFAULT_USER_ID:
        raise HTTPException(404, "Alert not found")
    return a


def _changed(db: Session, alert: Optional[Alert], type_: str) -> None:
    bump_alerts_version(db)
    emit_event(db, "alerts_changed", {"alert_id": alert.id if alert else None, "change": type_})
    db.commit()
    monitor.wake()


def _current_price(db: Session, stock: Stock, exchange: str) -> tuple[Optional[float], Optional[str]]:
    try:
        q = market_data.fetch_quote_detail(db, stock, exchange)
        return q.ltp, q.data_status
    except ProviderError:
        row = db.scalar(select(Quote).where(Quote.stock_id == stock.id, Quote.exchange == exchange))
        return (row.ltp, row.data_status) if row else (None, None)


@router.get("")
def list_alerts(status: str = Query("", pattern="^(|active|paused|triggered)$"), db: Session = Depends(get_db)):
    q = select(Alert).where(Alert.user_id == DEFAULT_USER_ID).order_by(Alert.status, Alert.created_at.desc())
    if status:
        q = q.where(Alert.status == status)
    alerts = db.scalars(q).all()
    quotes = {(r.stock_id, r.exchange): r for r in db.scalars(select(Quote).where(
        Quote.stock_id.in_({a.stock_id for a in alerts} or {-1})))}
    is_open = market_open(db)
    counts = {"active": 0, "paused": 0, "triggered": 0}
    for a in alerts:
        counts[a.status] = counts.get(a.status, 0) + 1
    return {"items": [alert_to_dict(a, quotes.get((a.stock_id, a.exchange)), is_open) for a in alerts],
            "counts": counts}


@router.post("", status_code=201)
def create_alert(body: AlertIn, db: Session = Depends(get_db)):
    stock = db.get(Stock, body.stock_id)
    if stock is None:
        raise HTTPException(404, "Stock not found")
    if body.exchange == "NSE" and not stock.nse_symbol:
        raise HTTPException(400, f"{stock.company_name} is not listed on NSE - choose BSE")
    if body.exchange == "BSE" and not stock.bse_code:
        raise HTTPException(400, f"{stock.company_name} is not listed on BSE - choose NSE")
    price, status = _current_price(db, stock, body.exchange)
    base = body.base_price
    if body.condition in ("pct_up", "pct_down") and not base:
        if price is None:
            raise HTTPException(503, "Current price unavailable - enter a reference price for the % alert")
        base = price
    try:
        target = compute_target(body.condition, body.target_price, body.percent, base)
    except ValueError as e:
        raise HTTPException(422, str(e))
    a = Alert(user_id=DEFAULT_USER_ID, stock_id=stock.id, exchange=body.exchange, condition=body.condition,
              target_price=target, percent=body.percent, base_price=base, channels=body.channels,
              frequency=body.frequency, cooldown_minutes=body.cooldown_minutes, note=body.note,
              status="active", armed=True)
    db.add(a)
    db.flush()
    _changed(db, a, "created")
    db.refresh(a)
    return {"alert": alert_to_dict(a), "current_price": price, "current_price_status": status,
            "warning": already_met_warning(a.condition, target, price)}


@router.get("/triggers")
def trigger_history(only_open: bool = False, limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
    q = select(AlertTrigger).where(AlertTrigger.user_id == DEFAULT_USER_ID).order_by(AlertTrigger.triggered_at.desc())
    if only_open:
        q = q.where(AlertTrigger.acknowledged_at.is_(None))
    return {"items": [trigger_to_dict(t) for t in db.scalars(q.limit(limit))]}


@router.post("/triggers/{trigger_id}/acknowledge")
def ack_trigger(trigger_id: int, db: Session = Depends(get_db)):
    return {"acknowledged": acknowledge(db, trigger_id, via="website")}


@router.post("/acknowledge-all")
def ack_all(db: Session = Depends(get_db)):
    return {"acknowledged": acknowledge(db, None, via="website")}


@router.get("/{alert_id}")
def get_alert(alert_id: int, db: Session = Depends(get_db)):
    a = _get(db, alert_id)
    triggers = db.scalars(select(AlertTrigger).where(AlertTrigger.alert_id == a.id)
                          .order_by(AlertTrigger.triggered_at.desc()).limit(20)).all()
    return {"alert": alert_to_dict(a), "triggers": [trigger_to_dict(t) for t in triggers]}


@router.put("/{alert_id}")
def update_alert(alert_id: int, body: AlertUpdate, db: Session = Depends(get_db)):
    a = _get(db, alert_id)
    data = body.model_dump(exclude_unset=True)
    if "exchange" in data:
        if data["exchange"] == "NSE" and not a.stock.nse_symbol or data["exchange"] == "BSE" and not a.stock.bse_code:
            raise HTTPException(400, f"Not listed on {data['exchange']}")
    for f in ("channels", "frequency", "cooldown_minutes", "note", "exchange"):
        if f in data:
            setattr(a, f, data[f])
    cond = data.get("condition", a.condition)
    if any(k in data for k in ("condition", "target_price", "percent", "base_price")):
        try:
            a.target_price = compute_target(cond, data.get("target_price", a.target_price),
                                            data.get("percent", a.percent), data.get("base_price", a.base_price))
        except ValueError as e:
            raise HTTPException(422, str(e))
        a.condition = cond
        a.percent = data.get("percent", a.percent)
        a.base_price = data.get("base_price", a.base_price)
        a.armed = True       # a changed rule starts fresh
        if a.status == "triggered":
            a.status = "active"
    a.updated_at = utcnow()
    _changed(db, a, "updated")
    return {"alert": alert_to_dict(a), "warning": already_met_warning(a.condition, a.target_price, a.last_price)}


@router.post("/{alert_id}/pause")
def pause(alert_id: int, db: Session = Depends(get_db)):
    a = _get(db, alert_id)
    if a.status == "active":
        a.status = "paused"
    _changed(db, a, "paused")
    return {"alert": alert_to_dict(a)}


@router.post("/{alert_id}/resume")
def resume(alert_id: int, db: Session = Depends(get_db)):
    a = _get(db, alert_id)
    if a.status == "paused":
        a.status = "active"
    _changed(db, a, "resumed")
    return {"alert": alert_to_dict(a)}


@router.post("/{alert_id}/reset")
def reset(alert_id: int, db: Session = Depends(get_db)):
    """Re-activate a triggered alert (it will fire again when the condition is met)."""
    a = _get(db, alert_id)
    a.status, a.armed = "active", True
    _changed(db, a, "reset")
    return {"alert": alert_to_dict(a), "warning": already_met_warning(a.condition, a.target_price, a.last_price)}


@router.delete("/{alert_id}")
def delete_alert(alert_id: int, db: Session = Depends(get_db)):
    a = _get(db, alert_id)
    db.delete(a)
    _changed(db, None, "deleted")
    return {"deleted": alert_id}
