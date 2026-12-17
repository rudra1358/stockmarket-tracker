"""
ORM models (tables).

Convention: every timestamp is stored as *naive UTC* (`utcnow()`), and the API
serialises it with a trailing "Z" so the browser converts it to local (IST) time.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer,
    String, Text, UniqueConstraint, select,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database import Base, session_scope


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --------------------------------------------------------------------------- users
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="Me")
    email: Mapped[Optional[str]] = mapped_column(String(255))
    phone_number: Mapped[Optional[str]] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    settings: Mapped["UserSettings"] = relationship(back_populates="user", uselist=False, cascade="all, delete-orphan")


class UserSettings(Base):
    """Non-secret preferences editable from the Settings page."""
    __tablename__ = "user_settings"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    telegram_chat_id: Mapped[Optional[str]] = mapped_column(String(64))
    callmebot_username: Mapped[Optional[str]] = mapped_column(String(64))   # Telegram @username for CallMeBot voice calls
    ntfy_topic: Mapped[Optional[str]] = mapped_column(String(128))
    whatsapp_number: Mapped[Optional[str]] = mapped_column(String(20))
    # channels used when an alert doesn't specify its own
    default_channels: Mapped[list] = mapped_column(JSON, default=lambda: ["sound", "browser", "telegram"])
    alert_sound: Mapped[str] = mapped_column(String(32), default="siren")
    volume: Mapped[int] = mapped_column(Integer, default=90)                # 0-100
    # Reminders while a trigger is NOT acknowledged
    reminder_interval_min: Mapped[int] = mapped_column(Integer, default=5)
    max_reminders: Mapped[int] = mapped_column(Integer, default=2)
    # Phone calls
    call_max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    call_retry_interval_min: Mapped[int] = mapped_column(Integer, default=2)
    voice_language: Mapped[str] = mapped_column(String(16), default="en-IN")
    # Monitoring
    poll_interval_sec: Mapped[int] = mapped_column(Integer, default=15)
    closed_market_interval_sec: Mapped[int] = mapped_column(Integer, default=300)
    data_provider: Mapped[Optional[str]] = mapped_column(String(32))        # overrides env when set
    theme: Mapped[str] = mapped_column(String(10), default="dark")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    user: Mapped[User] = relationship(back_populates="settings")


# --------------------------------------------------------------------------- stocks
class Stock(Base):
    """One listed company. A company listed on both exchanges is ONE row
    (joined by ISIN) with both `nse_symbol` and `bse_code` filled."""
    __tablename__ = "stocks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_name: Mapped[str] = mapped_column(String(255), index=True)
    nse_symbol: Mapped[Optional[str]] = mapped_column(String(40), unique=True)
    bse_code: Mapped[Optional[str]] = mapped_column(String(12), unique=True)
    bse_symbol: Mapped[Optional[str]] = mapped_column(String(40))
    isin: Mapped[Optional[str]] = mapped_column(String(12), unique=True)
    series: Mapped[Optional[str]] = mapped_column(String(4))
    exchange: Mapped[str] = mapped_column(String(8), default="NSE")          # NSE | BSE | BOTH
    sector: Mapped[str] = mapped_column(String(64), default="Others", index=True)
    industry: Mapped[Optional[str]] = mapped_column(String(128))
    bse_group: Mapped[Optional[str]] = mapped_column(String(4))
    face_value: Mapped[Optional[float]] = mapped_column(Float)
    shares_outstanding: Mapped[Optional[float]] = mapped_column(Float)
    market_cap_cr: Mapped[Optional[float]] = mapped_column(Float)            # last known, ₹ crore
    angel_token_nse: Mapped[Optional[str]] = mapped_column(String(16))
    angel_token_bse: Mapped[Optional[str]] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(32), default="sync")          # sync | seed
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("exchange IN ('NSE','BSE','BOTH')", name="ck_stock_exchange"),
    )

    def exchanges(self) -> list[str]:
        out = []
        if self.nse_symbol:
            out.append("NSE")
        if self.bse_code:
            out.append("BSE")
        return out


class Quote(Base):
    """Latest known price per (stock, exchange). Written by the market-data
    layer; read by the API and the monitor. Every row records WHERE the price
    came from and HOW fresh it is - we never show a price without that."""
    __tablename__ = "quotes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"))
    exchange: Mapped[str] = mapped_column(String(4))
    ltp: Mapped[Optional[float]] = mapped_column(Float)
    open: Mapped[Optional[float]] = mapped_column(Float)
    high: Mapped[Optional[float]] = mapped_column(Float)
    low: Mapped[Optional[float]] = mapped_column(Float)
    prev_close: Mapped[Optional[float]] = mapped_column(Float)
    change: Mapped[Optional[float]] = mapped_column(Float)
    pchange: Mapped[Optional[float]] = mapped_column(Float, index=True)
    volume: Mapped[Optional[float]] = mapped_column(Float, index=True)
    traded_value_cr: Mapped[Optional[float]] = mapped_column(Float)
    week52_high: Mapped[Optional[float]] = mapped_column(Float)
    week52_low: Mapped[Optional[float]] = mapped_column(Float)
    market_cap_cr: Mapped[Optional[float]] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(32))
    data_status: Mapped[str] = mapped_column(String(16))   # LIVE | DELAYED | EOD | SIMULATED
    exchange_ts: Mapped[Optional[datetime]] = mapped_column(DateTime)   # time the exchange printed it (UTC)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    stock: Mapped[Stock] = relationship()

    __table_args__ = (UniqueConstraint("stock_id", "exchange", name="uq_quote_stock_exchange"),)


class IndexQuote(Base):
    __tablename__ = "index_quotes"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    ltp: Mapped[Optional[float]] = mapped_column(Float)
    change: Mapped[Optional[float]] = mapped_column(Float)
    pchange: Mapped[Optional[float]] = mapped_column(Float)
    open: Mapped[Optional[float]] = mapped_column(Float)
    high: Mapped[Optional[float]] = mapped_column(Float)
    low: Mapped[Optional[float]] = mapped_column(Float)
    prev_close: Mapped[Optional[float]] = mapped_column(Float)
    week52_high: Mapped[Optional[float]] = mapped_column(Float)
    week52_low: Mapped[Optional[float]] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(32))
    data_status: Mapped[str] = mapped_column(String(16))
    exchange_ts: Mapped[Optional[datetime]] = mapped_column(DateTime)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PriceTick(Base):
    """Prices sampled by the monitor for alert/watchlist stocks. Used to draw
    the 1-day chart when the data source has no intraday endpoint."""
    __tablename__ = "price_ticks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"))
    exchange: Mapped[str] = mapped_column(String(4))
    price: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(32))
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (Index("ix_ticks_stock_ts", "stock_id", "exchange", "ts"),)


# --------------------------------------------------------------------------- alerts
ALERT_CONDITIONS = ("above", "below", "reaches", "pct_up", "pct_down")
ALERT_STATUSES = ("active", "paused", "triggered")


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"), index=True)
    exchange: Mapped[str] = mapped_column(String(4), default="NSE")
    condition: Mapped[str] = mapped_column(String(16))
    # For above/below/reaches: the user's price. For pct_*: the computed
    # threshold (base_price ± percent) so it can be displayed and compared.
    target_price: Mapped[float] = mapped_column(Float)
    percent: Mapped[Optional[float]] = mapped_column(Float)
    base_price: Mapped[Optional[float]] = mapped_column(Float)              # reference price for pct_* alerts
    channels: Mapped[list] = mapped_column(JSON, default=list)
    frequency: Mapped[str] = mapped_column(String(12), default="once")      # once | recurring
    cooldown_minutes: Mapped[int] = mapped_column(Integer, default=30)
    status: Mapped[str] = mapped_column(String(12), default="active", index=True)
    armed: Mapped[bool] = mapped_column(Boolean, default=True)              # False after firing until re-armed
    note: Mapped[Optional[str]] = mapped_column(String(255))
    last_price: Mapped[Optional[float]] = mapped_column(Float)
    last_price_status: Mapped[Optional[str]] = mapped_column(String(16))
    last_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    trigger_count: Mapped[int] = mapped_column(Integer, default=0)
    triggered_at: Mapped[Optional[datetime]] = mapped_column(DateTime)      # last trigger time
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    stock: Mapped[Stock] = relationship()

    __table_args__ = (
        CheckConstraint("condition IN ('above','below','reaches','pct_up','pct_down')", name="ck_alert_condition"),
        CheckConstraint("status IN ('active','paused','triggered')", name="ck_alert_status"),
        CheckConstraint("frequency IN ('once','recurring')", name="ck_alert_frequency"),
        CheckConstraint("exchange IN ('NSE','BSE')", name="ck_alert_exchange"),
        CheckConstraint("target_price > 0", name="ck_alert_target_positive"),
    )


class AlertTrigger(Base):
    """One row each time an alert's condition is satisfied ('fired')."""
    __tablename__ = "alert_triggers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alerts.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    price: Mapped[float] = mapped_column(Float)
    target_price: Mapped[float] = mapped_column(Float)
    condition: Mapped[str] = mapped_column(String(16))
    data_source: Mapped[str] = mapped_column(String(32))
    data_status: Mapped[str] = mapped_column(String(16))
    triggered_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    ack_via: Mapped[Optional[str]] = mapped_column(String(32))
    reminders_sent: Mapped[int] = mapped_column(Integer, default=0)
    next_reminder_at: Mapped[Optional[datetime]] = mapped_column(DateTime)

    alert: Mapped[Alert] = relationship()


class WatchlistItem(Base):
    __tablename__ = "watchlist"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    stock: Mapped[Stock] = relationship()

    __table_args__ = (UniqueConstraint("user_id", "stock_id", name="uq_watch_user_stock"),)


class NotificationHistory(Base):
    """One row per notification attempt on one channel.

    delivery_status:
      pending   - being sent
      sent      - provider ACCEPTED it (e.g. call queued, email accepted by SMTP)
      delivered - provider CONFIRMED delivery (Telegram ok, call answered,
                  browser tab displayed it)
      failed    - provider reported an error (error column says why)
      skipped   - channel not configured / not applicable
    """
    __tablename__ = "notification_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    alert_id: Mapped[Optional[int]] = mapped_column(ForeignKey("alerts.id", ondelete="SET NULL"), index=True)
    trigger_id: Mapped[Optional[int]] = mapped_column(ForeignKey("alert_triggers.id", ondelete="SET NULL"), index=True)
    notification_type: Mapped[str] = mapped_column(String(24))   # channel name
    kind: Mapped[str] = mapped_column(String(16), default="alert")  # alert | reminder | test | system
    message: Mapped[str] = mapped_column(Text)
    delivery_status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    provider_ref: Mapped[Optional[str]] = mapped_column(String(128))
    error: Mapped[Optional[str]] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("delivery_status IN ('pending','sent','delivered','failed','skipped')", name="ck_notif_status"),
    )


# --------------------------------------------------------------------------- system
class AppEvent(Base):
    """Small event log the browser follows via Server-Sent Events. Works even
    when the monitor runs in a different process than the web server."""
    __tablename__ = "app_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner: Mapped[str] = mapped_column(String(80))             # host:pid:uuid of the lease holder
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_beat: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    cycles: Mapped[int] = mapped_column(Integer, default=0)
    last_cycle_ms: Mapped[Optional[int]] = mapped_column(Integer)
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    info: Mapped[dict] = mapped_column(JSON, default=dict)


class SystemState(Base):
    __tablename__ = "system_state"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


# --------------------------------------------------------------------------- helpers
DEFAULT_USER_ID = 1


def ensure_default_user() -> None:
    """Single-user app: make sure user #1 and its settings exist.
    (The schema supports multiple users if you add sign-up later.)"""
    with session_scope() as db:
        user = db.get(User, DEFAULT_USER_ID)
        if user is None:
            user = User(id=DEFAULT_USER_ID, name="Me")
            db.add(user)
            db.flush()
        if db.get(UserSettings, DEFAULT_USER_ID) is None:
            db.add(UserSettings(user_id=DEFAULT_USER_ID))


def get_state(db, key: str, default=None):
    row = db.get(SystemState, key)
    return row.value if row else default


def set_state(db, key: str, value) -> None:
    row = db.get(SystemState, key)
    if row is None:
        db.add(SystemState(key=key, value=value))
    else:
        row.value = value
        row.updated_at = utcnow()


def emit_event(db, type_: str, payload: dict) -> None:
    db.add(AppEvent(type=type_, payload=payload))


__all__ = [n for n in dir() if not n.startswith("_")] + ["select"]
