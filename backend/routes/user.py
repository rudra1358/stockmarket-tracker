"""Watchlist, notification history and settings."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import config
from ..database import get_db
from ..models import (
    DEFAULT_USER_ID, Alert, NotificationHistory, Stock, User, UserSettings, WatchlistItem,
)
from ..schemas import DisplayedIn, SettingsIn, WatchIn
from ..security import require_auth
from ..services.channels import ALL_CHANNELS, CHANNEL_LABELS
from ..services.notification_service import mark_browser_displayed, send_test
from ..services.quote_service import iso, market_data
from .common import history_to_dict, load_quotes, market_open, stock_to_dict

router = APIRouter(prefix="/api", dependencies=[Depends(require_auth)])


# ------------------------------------------------------------------ watchlist
@router.get("/watchlist", tags=["watchlist"])
def get_watchlist(db: Session = Depends(get_db)):
    items = db.scalars(select(WatchlistItem).where(WatchlistItem.user_id == DEFAULT_USER_ID)
                       .order_by(WatchlistItem.created_at.desc())).all()
    quotes = load_quotes(db, [i.stock_id for i in items])
    alert_counts = dict(db.execute(select(Alert.stock_id, func.count()).where(
        Alert.user_id == DEFAULT_USER_ID, Alert.status == "active").group_by(Alert.stock_id)).all())
    is_open = market_open(db)
    return {"items": [{**stock_to_dict(i.stock, quotes, is_open), "added_at": iso(i.created_at),
                       "active_alerts": alert_counts.get(i.stock_id, 0)} for i in items]}


@router.post("/watchlist", tags=["watchlist"], status_code=201)
def add_watch(body: WatchIn, db: Session = Depends(get_db)):
    if db.get(Stock, body.stock_id) is None:
        raise HTTPException(404, "Stock not found")
    try:
        db.add(WatchlistItem(user_id=DEFAULT_USER_ID, stock_id=body.stock_id))
        db.commit()
    except IntegrityError:
        db.rollback()
    return {"ok": True}


@router.delete("/watchlist/{stock_id}", tags=["watchlist"])
def remove_watch(stock_id: int, db: Session = Depends(get_db)):
    item = db.scalar(select(WatchlistItem).where(WatchlistItem.user_id == DEFAULT_USER_ID,
                                                 WatchlistItem.stock_id == stock_id))
    if item:
        db.delete(item)
        db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ notification history
@router.get("/notifications", tags=["notifications"])
def notifications(channel: str = "", status: str = Query("", pattern="^(|pending|sent|delivered|failed|skipped)$"),
                  kind: str = Query("", pattern="^(|alert|reminder|test|system)$"),
                  page: int = Query(1, ge=1), page_size: int = Query(50, ge=10, le=200), db: Session = Depends(get_db)):
    q = select(NotificationHistory).where(NotificationHistory.user_id == DEFAULT_USER_ID)
    if channel:
        q = q.where(NotificationHistory.notification_type == channel)
    if status:
        q = q.where(NotificationHistory.delivery_status == status)
    if kind:
        q = q.where(NotificationHistory.kind == kind)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(NotificationHistory.created_at.desc())
                      .offset((page - 1) * page_size).limit(page_size)).all()
    summary = dict(db.execute(select(NotificationHistory.delivery_status, func.count())
                              .where(NotificationHistory.user_id == DEFAULT_USER_ID)
                              .group_by(NotificationHistory.delivery_status)).all())
    return {"total": total, "page": page, "items": [history_to_dict(r) for r in rows], "summary": summary}


@router.post("/notifications/displayed", tags=["notifications"])
def displayed(body: DisplayedIn, db: Session = Depends(get_db)):
    mark_browser_displayed(db, body.history_ids)
    return {"ok": True}


@router.get("/notifications/channels", tags=["notifications"])
def channels(db: Session = Depends(get_db)):
    integ = config.configured_integrations()
    s = db.get(UserSettings, DEFAULT_USER_ID)
    u = db.get(User, DEFAULT_USER_ID)
    needs = {
        "telegram": (integ["telegram"], bool(s.telegram_chat_id), "TELEGRAM_BOT_TOKEN in .env", "Telegram chat ID"),
        "callmebot_call": (integ["callmebot_call"], bool(s.callmebot_username), "CALLMEBOT_ENABLED in .env",
                           "Telegram @username"),
        "twilio_call": (integ["twilio_call"], bool(u.phone_number), "TWILIO_* in .env", "mobile number"),
        "email": (integ["email"], bool(u.email), "SMTP_* in .env", "email address"),
        "ntfy": (integ["ntfy"], bool(s.ntfy_topic), "NTFY_SERVER in .env", "ntfy topic"),
        "whatsapp": (integ["whatsapp"], bool(s.whatsapp_number or u.phone_number), "WHATSAPP_* in .env",
                     "WhatsApp number"),
        "browser": (True, True, "", ""), "sound": (True, True, "", ""),
    }
    out = []
    for ch in ALL_CHANNELS:
        server_ok, user_ok, server_need, user_need = needs[ch]
        missing = [m for ok, m in ((server_ok, server_need), (user_ok, user_need)) if not ok and m]
        out.append({"channel": ch, "label": CHANNEL_LABELS[ch], "ready": server_ok and user_ok,
                    "server_configured": server_ok, "user_configured": user_ok, "missing": missing})
    return {"channels": out}


# ------------------------------------------------------------------ settings
def _settings_dict(db: Session) -> dict:
    s = db.get(UserSettings, DEFAULT_USER_ID)
    u = db.get(User, DEFAULT_USER_ID)
    return {
        "name": u.name, "email": u.email, "phone_number": u.phone_number,
        "telegram_chat_id": s.telegram_chat_id, "callmebot_username": s.callmebot_username,
        "ntfy_topic": s.ntfy_topic, "ntfy_server": config.ntfy_server, "whatsapp_number": s.whatsapp_number,
        "default_channels": s.default_channels, "alert_sound": s.alert_sound, "volume": s.volume,
        "reminder_interval_min": s.reminder_interval_min, "max_reminders": s.max_reminders,
        "call_max_attempts": s.call_max_attempts, "call_retry_interval_min": s.call_retry_interval_min,
        "voice_language": s.voice_language, "poll_interval_sec": s.poll_interval_sec,
        "closed_market_interval_sec": s.closed_market_interval_sec, "data_provider": s.data_provider or "auto",
        "theme": s.theme,
        # booleans only - secrets never leave the server
        "integrations": config.configured_integrations(),
        "provider": market_data.provider_overview(db),
    }


@router.get("/settings", tags=["settings"])
def get_settings(db: Session = Depends(get_db)):
    return _settings_dict(db)


@router.put("/settings", tags=["settings"])
def put_settings(body: SettingsIn, db: Session = Depends(get_db)):
    data = body.model_dump(exclude_unset=True)
    s = db.get(UserSettings, DEFAULT_USER_ID)
    u = db.get(User, DEFAULT_USER_ID)
    if data.get("data_provider") == "angelone" and not config.configured_integrations()["angelone"]:
        raise HTTPException(400, "Angel One credentials are not set in .env yet (see README)")
    for f in ("name", "email", "phone_number"):
        if f in data:
            setattr(u, f, data[f] or (None if f != "name" else "Me"))
    for f, v in data.items():
        if f in ("name", "email", "phone_number"):
            continue
        if f == "data_provider":
            v = None if v == "auto" else v
        elif isinstance(v, str):
            v = v or None
        setattr(s, f, v)
    db.commit()
    if "data_provider" in data:
        market_data.clear_cache()   # drop cached data from the previous provider
        from ..services.stock_monitor import monitor
        monitor.wake()
    return _settings_dict(db)


@router.post("/settings/test/{channel}", tags=["settings"])
def test_channel(channel: str, db: Session = Depends(get_db)):
    """Send a real test notification on ONE channel and report what the provider said."""
    if channel not in ALL_CHANNELS:
        raise HTTPException(404, "Unknown channel")
    return send_test(db, channel, wait=True)
