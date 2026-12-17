"""Dashboard data: indices, market status, top movers."""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Quote, Stock, get_state, utcnow
from ..security import require_auth
from ..services.quote_service import iso, market_data
from .common import market_open, stock_to_dict

router = APIRouter(prefix="/api/market", tags=["market"], dependencies=[Depends(require_auth)])


@router.get("/overview")
def overview(db: Session = Depends(get_db)):
    status = market_data.market_status(db)
    indices = market_data.get_indices(db)
    is_open = bool(status.get("is_open"))
    return {
        "market_status": status,
        "provider": market_data.provider_overview(db),
        "simulated": market_data.is_simulated(db),
        "indices": [{
            "name": i.name, "ltp": i.ltp, "change": i.change, "pchange": i.pchange, "open": i.open, "high": i.high,
            "low": i.low, "prev_close": i.prev_close, "week52_high": i.week52_high, "week52_low": i.week52_low,
            "source": i.source, "data_status": i.data_status,
            "display_status": market_data.display_status(i.data_status, i.fetched_at, is_open),
            "exchange_ts": iso(i.exchange_ts), "fetched_at": iso(i.fetched_at),
        } for i in indices],
        "snapshot": get_state(db, "snapshot"),
        "bhavcopy": get_state(db, "bhavcopy"),
    }


@router.get("/movers")
def movers(kind: str = Query("gainers", pattern="^(gainers|losers|active)$"),
           limit: int = Query(10, ge=1, le=50), db: Session = Depends(get_db)):
    """Top gainers / losers / most active, computed from the latest stored quotes.
    Only quotes from the latest trading session are considered."""
    is_open = market_open(db)
    newest = db.scalar(select(Quote.fetched_at).where(Quote.exchange == "NSE").order_by(Quote.fetched_at.desc()).limit(1))
    if newest is None:
        return {"kind": kind, "items": [], "note": "No prices stored yet - waiting for the first market snapshot."}
    cutoff = newest - timedelta(hours=20)
    q = (select(Stock, Quote).join(Quote, and_(Quote.stock_id == Stock.id, Quote.exchange == "NSE"))
         .where(Stock.is_active.is_(True), Quote.fetched_at >= cutoff, Quote.pchange.is_not(None)))
    if kind == "gainers":
        q = q.where(Quote.pchange > 0).order_by(Quote.pchange.desc())
    elif kind == "losers":
        q = q.where(Quote.pchange < 0).order_by(Quote.pchange.asc())
    else:
        q = q.where(Quote.volume.is_not(None)).order_by(Quote.volume.desc())
    # ignore illiquid stocks for gainers/losers (tiny volumes give silly % moves)
    if kind != "active":
        q = q.where((Quote.volume.is_(None)) | (Quote.volume >= 10_000))
    rows = db.execute(q.limit(limit)).all()
    return {"kind": kind, "as_of": iso(newest), "items": [stock_to_dict(s, {(s.id, "NSE"): qt}, is_open) for s, qt in rows],
            "generated_at": iso(utcnow())}
