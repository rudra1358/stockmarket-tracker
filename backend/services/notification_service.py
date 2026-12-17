"""
Notification dispatcher.

Flow when an alert fires:
  monitor -> dispatch_trigger(trigger_id)
     -> builds the message once (text / Telegram HTML / voice sentence)
     -> for each channel: a NotificationHistory row ('pending')
     -> sends on a thread pool (a slow phone call never blocks price monitoring)
     -> retries transient failures (3 attempts, 2s/8s backoff)
     -> stores the provider's real answer: delivered / sent / failed / skipped
  browser + sound -> an 'alert_triggered' event on the SSE stream; the tab
     confirms it displayed the popup -> 'delivered'.

Reminders: while a trigger is NOT acknowledged, the remote channels are repeated
every `reminder_interval_min`, at most `max_reminders` times. Acknowledge from
the website, the Telegram button, or by sending /ack to the bot.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..database import session_scope
from ..models import (
    DEFAULT_USER_ID, Alert, AlertTrigger, NotificationHistory, User, UserSettings, emit_event, utcnow,
)
from .alert_engine import describe
from .channels import (
    BROWSER_CHANNELS, CHANNEL_SENDERS, ChannelResult, NotificationContext, twilio_call_status,
)
from .market_data.market_hours import IST

log = logging.getLogger(__name__)

_executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="notify")
RETRY_DELAYS = (2, 8)
SOURCE_LABELS = {"nse_public": "NSE website", "bse_public": "BSE website", "angelone": "Angel One SmartAPI",
                 "simulated": "SIMULATED test data", "nse_bhavcopy": "NSE end-of-day file"}


def _fmt_time(dt) -> str:
    if dt is None:
        return "-"
    from datetime import timezone
    return dt.replace(tzinfo=timezone.utc).astimezone(IST).strftime("%d %b %Y, %I:%M:%S %p IST")


def _rupees_spoken(v: float) -> str:
    r = int(v)
    p = int(round((v - r) * 100))
    if p == 100:
        r, p = r + 1, 0
    return f"{r} rupees" + (f" and {p} paise" if p else "")


def user_snapshot(db: Session, user_id: int = DEFAULT_USER_ID) -> tuple[dict, dict]:
    u = db.get(User, user_id)
    s = db.get(UserSettings, user_id)
    user = {"name": u.name if u else "", "email": u.email if u else None, "phone_number": u.phone_number if u else None,
            "telegram_chat_id": s.telegram_chat_id if s else None, "callmebot_username": s.callmebot_username if s else None,
            "ntfy_topic": s.ntfy_topic if s else None, "whatsapp_number": s.whatsapp_number if s else None}
    prefs = {"voice_language": s.voice_language if s else "en-IN", "alert_sound": s.alert_sound if s else "siren",
             "volume": s.volume if s else 90, "reminder_interval_min": s.reminder_interval_min if s else 5,
             "max_reminders": s.max_reminders if s else 2, "call_max_attempts": s.call_max_attempts if s else 3,
             "call_retry_interval_min": s.call_retry_interval_min if s else 2}
    return user, prefs


def build_trigger_context(db: Session, trig: AlertTrigger, kind: str = "alert") -> NotificationContext:
    alert = db.get(Alert, trig.alert_id)
    stock = alert.stock
    user, prefs = user_snapshot(db, trig.user_id)
    sim = trig.data_status == "SIMULATED"
    prefix = "[TEST - SIMULATED PRICE] " if sim else ""
    rem = f"REMINDER {trig.reminders_sent + 1}: " if kind == "reminder" else ""
    sym = stock.nse_symbol if alert.exchange == "NSE" else (stock.bse_symbol or stock.bse_code)
    cond = describe(alert.condition, trig.target_price, alert.percent, alert.base_price)
    src = SOURCE_LABELS.get(trig.data_source, trig.data_source)
    title = f"{prefix}{rem}🔔 {sym} {cond} - now ₹{trig.price:,.2f}"
    lines = [
        f"{prefix}{rem}Stock alert triggered",
        f"Stock: {stock.company_name} ({alert.exchange}: {sym})",
        f"Condition: {cond}",
        f"Target price: ₹{trig.target_price:,.2f}",
        f"Detected price: ₹{trig.price:,.2f}",
        f"Data: {trig.data_status} from {src}",
        f"Detected at: {_fmt_time(trig.triggered_at)}",
    ]
    if alert.note:
        lines.append(f"Note: {alert.note}")
    lines.append(f"Alert #{alert.id} · trigger #{trig.id}")
    text = "\n".join(lines)
    import html as _h
    html_text = (f"<b>{_h.escape(prefix + rem)}🔔 Stock alert triggered</b>\n"
                 f"<b>{_h.escape(stock.company_name)}</b> ({alert.exchange}: <code>{_h.escape(sym or '')}</code>)\n"
                 f"Condition: {_h.escape(cond)}\n"
                 f"Target: <b>₹{trig.target_price:,.2f}</b>\n"
                 f"Detected price: <b>₹{trig.price:,.2f}</b>\n"
                 f"Data: {trig.data_status} · {_h.escape(src)}\n"
                 f"Time: {_h.escape(_fmt_time(trig.triggered_at))}"
                 + (f"\nNote: {_h.escape(alert.note)}" if alert.note else ""))
    voice = (("This is a test with simulated prices. " if sim else "") + "Attention! " +
             f"Your {stock.company_name} stock has reached your target price of {_rupees_spoken(trig.target_price)}. "
             f"The current detected price is {_rupees_spoken(trig.price)}.")
    return NotificationContext(
        kind=kind, title=title, text=text, html_text=html_text, voice=voice, trigger_id=trig.id,
        alert_id=alert.id, user=user, prefs=prefs,
        extra={"stock": f"{stock.company_name} ({sym})", "target": f"₹{trig.target_price:,.2f}",
               "price": f"₹{trig.price:,.2f}", "condition": cond, "time": _fmt_time(trig.triggered_at),
               "symbol": sym, "exchange": alert.exchange, "stock_id": stock.id, "simulated": sim},
    )


# ------------------------------------------------------------------ sending
def _send_with_retries(channel: str, history_id: int, ctx: NotificationContext) -> None:
    sender = CHANNEL_SENDERS[channel]
    attempts = 0
    result: Optional[ChannelResult] = None
    while True:
        attempts += 1
        try:
            result = sender(ctx)
        except Exception as e:  # noqa: BLE001 - a bug in one channel must not kill others
            log.exception("channel %s crashed", channel)
            result = ChannelResult("failed", error=f"internal error: {e}", retryable=False)
        if result.status != "failed" or not result.retryable or attempts > len(RETRY_DELAYS):
            break
        time.sleep(RETRY_DELAYS[attempts - 1])
    with session_scope() as db:
        row = db.get(NotificationHistory, history_id)
        if row:
            row.delivery_status = result.status
            row.provider_ref = result.provider_ref
            row.error = result.error
            row.attempts = attempts
            emit_event(db, "notification_update", {"id": row.id, "channel": channel, "status": result.status,
                                                    "error": result.error, "trigger_id": row.trigger_id})
    lvl = logging.WARNING if result.status == "failed" else logging.INFO
    log.log(lvl, "notify %s -> %s %s", channel, result.status, result.error or "")


def dispatch(db: Session, ctx: NotificationContext, channels: list[str], user_id: int = DEFAULT_USER_ID,
             wait: bool = False) -> list[int]:
    """Create history rows and send. Caller's session is committed here."""
    ids: list[int] = []
    jobs = []
    browser_rows = {}
    for ch in dict.fromkeys(channels):          # de-duplicate, keep order
        if ch not in CHANNEL_SENDERS and ch not in BROWSER_CHANNELS:
            continue
        row = NotificationHistory(user_id=user_id, alert_id=ctx.alert_id, trigger_id=ctx.trigger_id,
                                  notification_type=ch, kind=ctx.kind, message=ctx.text, delivery_status="pending")
        db.add(row)
        db.flush()
        ids.append(row.id)
        if ch in BROWSER_CHANNELS:
            row.delivery_status = "sent"
            row.provider_ref = "queued for open browser tabs"
            row.attempts = 1
            browser_rows[ch] = row.id
        else:
            jobs.append((ch, row.id))
    if browser_rows or ctx.kind in ("alert", "reminder"):
        emit_event(db, "alert_triggered" if ctx.kind != "test" else "test_notification", {
            "trigger_id": ctx.trigger_id, "alert_id": ctx.alert_id, "kind": ctx.kind, "title": ctx.title,
            "text": ctx.text, "sound": "sound" in browser_rows, "desktop": "browser" in browser_rows,
            "history_ids": browser_rows, "sound_name": ctx.prefs.get("alert_sound", "siren"),
            "volume": ctx.prefs.get("volume", 90), **ctx.extra,
        })
    db.commit()
    futures = [_executor.submit(_send_with_retries, ch, hid, ctx) for ch, hid in jobs]
    if wait:
        for f in futures:
            f.result(timeout=120)
    return ids


def dispatch_trigger(trigger_id: int, kind: str = "alert", channels: Optional[list[str]] = None) -> list[int]:
    with session_scope() as db:
        trig = db.get(AlertTrigger, trigger_id)
        if trig is None or (kind == "reminder" and trig.acknowledged_at is not None):
            return []
        alert = db.get(Alert, trig.alert_id)
        chans = list(channels if channels is not None else (alert.channels or []))
        ctx = build_trigger_context(db, trig, kind)
        return dispatch(db, ctx, chans, user_id=trig.user_id)


def send_test(db: Session, channel: str, wait: bool = True) -> dict:
    user, prefs = user_snapshot(db)
    now = utcnow()
    ctx = NotificationContext(
        kind="test", title="✅ Test notification from Indian Stock Alert",
        text=("This is a TEST notification.\nIf you can read this, the "
              f"{channel} channel works.\nSent at {_fmt_time(now)}"),
        html_text=("<b>✅ Test notification</b>\nIf you can read this, the "
                   f"<b>{channel}</b> channel works.\nSent at {_fmt_time(now)}"),
        voice=("Hello! This is a test call from your Indian stock alert system. "
               "If you hear this, phone call alerts are working."),
        user=user, prefs=prefs,
        extra={"stock": "TEST", "target": "₹1,500.00", "price": "₹1,502.00", "condition": "test",
               "time": _fmt_time(now), "symbol": "TEST", "exchange": "NSE", "simulated": True},
    )
    ids = dispatch(db, ctx, [channel], wait=wait)
    if not ids:
        return {"channel": channel, "status": "failed", "error": "unknown channel"}
    db.expire_all()
    row = db.get(NotificationHistory, ids[0])
    return {"channel": channel, "status": row.delivery_status, "error": row.error, "provider_ref": row.provider_ref,
            "history_id": row.id}


# ------------------------------------------------------------------ acknowledgement
def acknowledge(db: Session, trigger_id: Optional[int], via: str, user_id: int = DEFAULT_USER_ID) -> int:
    q = update(AlertTrigger).where(AlertTrigger.user_id == user_id, AlertTrigger.acknowledged_at.is_(None))
    if trigger_id is not None:
        q = q.where(AlertTrigger.id == trigger_id)
    n = db.execute(q.values(acknowledged_at=utcnow(), ack_via=via, next_reminder_at=None)).rowcount
    emit_event(db, "alert_acknowledged", {"trigger_id": trigger_id, "via": via, "count": n})
    db.commit()
    return n


def mark_browser_displayed(db: Session, history_ids: list[int]) -> None:
    for hid in history_ids:
        row = db.get(NotificationHistory, hid)
        if row and row.notification_type in BROWSER_CHANNELS and row.delivery_status == "sent":
            row.delivery_status = "delivered"
            row.provider_ref = "displayed in browser"
    db.commit()


# ------------------------------------------------------------------ periodic jobs (called by the monitor)
REMOTE_REMINDER_CHANNELS = ("telegram", "callmebot_call", "twilio_call", "ntfy", "whatsapp", "sound", "browser")


def process_reminders(db: Session) -> int:
    now = utcnow()
    due = db.scalars(select(AlertTrigger).where(
        AlertTrigger.acknowledged_at.is_(None), AlertTrigger.next_reminder_at.is_not(None),
        AlertTrigger.next_reminder_at <= now)).all()
    sent = 0
    for trig in due:
        _, prefs = user_snapshot(db, trig.user_id)
        if trig.reminders_sent >= prefs["max_reminders"]:
            trig.next_reminder_at = None
            continue
        alert = db.get(Alert, trig.alert_id)
        chans = [c for c in (alert.channels or []) if c in REMOTE_REMINDER_CHANNELS]
        ctx = build_trigger_context(db, trig, "reminder")
        trig.reminders_sent += 1
        trig.next_reminder_at = (now + timedelta(minutes=prefs["reminder_interval_min"])
                                 if trig.reminders_sent < prefs["max_reminders"] else None)
        dispatch(db, ctx, chans, user_id=trig.user_id)
        sent += 1
    db.commit()
    return sent


def follow_up_twilio_calls(db: Session) -> None:
    """Ask Twilio whether queued calls were answered; re-call if not (up to the limit)."""
    rows = db.scalars(select(NotificationHistory).where(
        NotificationHistory.notification_type == "twilio_call", NotificationHistory.delivery_status == "sent",
        NotificationHistory.created_at <= utcnow() - timedelta(seconds=45),
        NotificationHistory.created_at >= utcnow() - timedelta(hours=2))).all()
    for row in rows:
        status = twilio_call_status(row.provider_ref) if row.provider_ref else None
        if status in (None, "queued", "ringing", "in-progress"):
            continue
        if status == "completed":
            row.delivery_status, row.error = "delivered", None
            row.provider_ref = f"{row.provider_ref} (answered)"
        else:
            row.delivery_status, row.error = "failed", f"call {status}"
            trig = db.get(AlertTrigger, row.trigger_id) if row.trigger_id else None
            if trig and trig.acknowledged_at is None and row.kind != "test":
                _, prefs = user_snapshot(db, trig.user_id)
                made = db.query(NotificationHistory).filter(
                    NotificationHistory.trigger_id == trig.id,
                    NotificationHistory.notification_type == "twilio_call").count()
                if made < prefs["call_max_attempts"]:
                    delay = prefs["call_retry_interval_min"] * 60
                    trig_id = trig.id
                    threading.Timer(delay, lambda: dispatch_trigger(trig_id, "reminder", ["twilio_call"])).start()
        emit_event(db, "notification_update", {"id": row.id, "channel": "twilio_call", "status": row.delivery_status})
    db.commit()


def fail_interrupted(db: Session) -> None:
    """Rows stuck in 'pending' (process restarted mid-send) are marked failed."""
    db.execute(update(NotificationHistory).where(
        NotificationHistory.delivery_status == "pending",
        NotificationHistory.created_at < utcnow() - timedelta(minutes=10)).values(
        delivery_status="failed", error="interrupted (server restarted while sending)"))
    db.commit()
