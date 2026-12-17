"""Serialisers shared by the route modules (DB rows -> JSON dicts)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Alert, AlertTrigger, NotificationHistory, Quote, Stock
from ..services.alert_engine import CONDITION_LABELS, describe
from ..services.quote_service import iso, market_data, quote_row_to_dict


def market_open(db: Session) -> bool:
    return bool(market_data.market_status(db).get("is_open"))


def stock_to_dict(s: Stock, quotes: Optional[dict] = None, is_open: bool = False) -> dict:
    quotes = quotes or {}
    return {
        "id": s.id, "company_name": s.company_name, "nse_symbol": s.nse_symbol, "bse_code": s.bse_code,
        "bse_symbol": s.bse_symbol, "isin": s.isin, "exchange": s.exchange, "exchanges": s.exchanges(),
        "sector": s.sector, "industry": s.industry, "series": s.series, "market_cap_cr": s.market_cap_cr,
        "is_active": s.is_active, "source": s.source,
        "quote": quote_row_to_dict(quotes.get((s.id, "NSE")) or quotes.get((s.id, "BSE")), is_open),
        "quote_bse": quote_row_to_dict(quotes.get((s.id, "BSE")), is_open) if s.bse_code else None,
    }


def load_quotes(db: Session, stock_ids: list[int]) -> dict:
    if not stock_ids:
        return {}
    return {(q.stock_id, q.exchange): q for q in db.scalars(select(Quote).where(Quote.stock_id.in_(stock_ids)))}


def alert_to_dict(a: Alert, quote: Optional[Quote] = None, is_open: bool = False) -> dict:
    s = a.stock
    return {
        "id": a.id, "stock_id": a.stock_id, "company_name": s.company_name, "nse_symbol": s.nse_symbol,
        "bse_code": s.bse_code, "exchange": a.exchange, "condition": a.condition,
        "condition_label": CONDITION_LABELS.get(a.condition, a.condition),
        "description": describe(a.condition, a.target_price, a.percent, a.base_price),
        "target_price": a.target_price, "percent": a.percent, "base_price": a.base_price, "channels": a.channels,
        "frequency": a.frequency, "cooldown_minutes": a.cooldown_minutes, "status": a.status, "armed": a.armed,
        "note": a.note, "last_price": a.last_price, "last_price_status": a.last_price_status,
        "last_checked_at": iso(a.last_checked_at), "trigger_count": a.trigger_count,
        "triggered_at": iso(a.triggered_at), "created_at": iso(a.created_at),
        "distance_pct": (round((a.target_price - a.last_price) / a.last_price * 100, 2)
                         if a.last_price else None),
        "quote": quote_row_to_dict(quote, is_open),
    }


def trigger_to_dict(t: AlertTrigger) -> dict:
    a = t.alert
    return {
        "id": t.id, "alert_id": t.alert_id, "company_name": a.stock.company_name if a else None,
        "symbol": (a.stock.nse_symbol or a.stock.bse_code) if a else None, "exchange": a.exchange if a else None,
        "price": t.price, "target_price": t.target_price, "condition": t.condition,
        "description": describe(t.condition, t.target_price, a.percent if a else None, a.base_price if a else None),
        "data_source": t.data_source, "data_status": t.data_status, "triggered_at": iso(t.triggered_at),
        "acknowledged_at": iso(t.acknowledged_at), "ack_via": t.ack_via, "reminders_sent": t.reminders_sent,
    }


def history_to_dict(n: NotificationHistory) -> dict:
    return {
        "id": n.id, "alert_id": n.alert_id, "trigger_id": n.trigger_id, "channel": n.notification_type,
        "kind": n.kind, "message": n.message, "delivery_status": n.delivery_status, "provider_ref": n.provider_ref,
        "error": n.error, "attempts": n.attempts, "created_at": iso(n.created_at), "updated_at": iso(n.updated_at),
    }
