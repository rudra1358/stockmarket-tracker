"""Company universe, search, details and charts."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Quote, Stock, WatchlistItem, DEFAULT_USER_ID, get_state
from ..security import require_auth
from ..services.market_data.base import ProviderError
from ..services.quote_service import iso, market_data, quote_data_to_dict
from ..services.universe import SECTORS
from .common import load_quotes, market_open, stock_to_dict

router = APIRouter(prefix="/api/stocks", tags=["stocks"], dependencies=[Depends(require_auth)])

SORTS = {"name": Stock.company_name, "price": Quote.ltp, "change": Quote.pchange, "volume": Quote.volume,
         "mcap": func.coalesce(Quote.market_cap_cr, Stock.market_cap_cr)}


@router.get("")
def list_stocks(
    q: str = "", sector: str = "", exchange: str = Query("", pattern="^(|NSE|BSE)$"),
    view: str = Query("all", pattern="^(all|gainers|losers|active)$"),
    sort: str = Query("mcap", pattern="^(name|price|change|volume|mcap)$"), order: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=10, le=200), db: Session = Depends(get_db),
):
    quote_exch = "BSE" if exchange == "BSE" else "NSE"
    base = (select(Stock, Quote).outerjoin(Quote, and_(Quote.stock_id == Stock.id, Quote.exchange == quote_exch))
            .where(Stock.is_active.is_(True)))
    if q.strip():
        like = f"%{q.strip()}%"
        base = base.where(or_(Stock.company_name.ilike(like), Stock.nse_symbol.ilike(like), Stock.bse_code.ilike(like),
                              Stock.bse_symbol.ilike(like)))
    if sector:
        base = base.where(Stock.sector == sector)
    if exchange == "NSE":
        base = base.where(Stock.nse_symbol.is_not(None))
    elif exchange == "BSE":
        base = base.where(Stock.bse_code.is_not(None))
    if view == "gainers":
        base = base.where(Quote.pchange > 0)
        sort, order = "change", "desc"
    elif view == "losers":
        base = base.where(Quote.pchange < 0)
        sort, order = "change", "asc"
    elif view == "active":
        base = base.where(Quote.volume.is_not(None))
        sort, order = "volume", "desc"
    total = db.scalar(select(func.count()).select_from(base.subquery()))
    col = SORTS[sort]
    nulls_last = case((col.is_(None), 1), else_=0)
    base = base.order_by(nulls_last, col.desc() if order == "desc" else col.asc(), Stock.company_name)
    rows = db.execute(base.offset((page - 1) * page_size).limit(page_size)).all()
    is_open = market_open(db)
    items = []
    for s, qt in rows:
        items.append(stock_to_dict(s, {(s.id, quote_exch): qt} if qt else {}, is_open))
    return {"total": total, "page": page, "page_size": page_size, "items": items,
            "universe_sync": get_state(db, "universe_sync"), "bhavcopy": get_state(db, "bhavcopy")}


@router.get("/sectors")
def sectors(db: Session = Depends(get_db)):
    counts = dict(db.execute(select(Stock.sector, func.count()).where(Stock.is_active.is_(True)).group_by(Stock.sector)).all())
    return {"sectors": [{"name": s, "count": counts.get(s, 0)} for s in SECTORS]}


@router.get("/search")
def search(q: str = Query(..., min_length=1, max_length=60), limit: int = Query(10, ge=1, le=25),
           db: Session = Depends(get_db)):
    """Autocomplete by company name, NSE symbol or BSE code. Exact/prefix matches rank first."""
    term = q.strip()
    up = term.upper()
    like = f"%{term}%"
    rank = case(
        (Stock.nse_symbol == up, 0), (Stock.bse_code == term, 0),
        (Stock.nse_symbol.ilike(f"{term}%"), 1), (Stock.company_name.ilike(f"{term}%"), 2),
        (Stock.bse_code.ilike(f"{term}%"), 2), (Stock.bse_symbol.ilike(f"{term}%"), 3),
        else_=4)
    rows = db.scalars(select(Stock).where(Stock.is_active.is_(True), or_(
        Stock.company_name.ilike(like), Stock.nse_symbol.ilike(like), Stock.bse_code.ilike(like),
        Stock.bse_symbol.ilike(like))).order_by(rank, func.length(Stock.company_name)).limit(limit)).all()
    quotes = load_quotes(db, [s.id for s in rows])
    is_open = market_open(db)
    return {"items": [stock_to_dict(s, quotes, is_open) for s in rows]}


def _get_stock(db: Session, stock_id: int) -> Stock:
    s = db.get(Stock, stock_id)
    if s is None:
        raise HTTPException(404, "Stock not found")
    return s


@router.get("/{stock_id}")
def stock_detail(stock_id: int, db: Session = Depends(get_db)):
    s = _get_stock(db, stock_id)
    quotes = load_quotes(db, [s.id])
    d = stock_to_dict(s, quotes, market_open(db))
    d["in_watchlist"] = db.scalar(select(WatchlistItem.id).where(
        WatchlistItem.user_id == DEFAULT_USER_ID, WatchlistItem.stock_id == s.id)) is not None
    return d


@router.get("/{stock_id}/quote")
def stock_quote(stock_id: int, exchange: str = Query("NSE", pattern="^(NSE|BSE)$"), db: Session = Depends(get_db)):
    """Fetch a FRESH quote from the market data provider."""
    s = _get_stock(db, stock_id)
    if exchange == "NSE" and not s.nse_symbol:
        raise HTTPException(400, "This company is not listed on NSE")
    if exchange == "BSE" and not s.bse_code:
        raise HTTPException(400, "This company is not listed on BSE")
    is_open = market_open(db)
    try:
        q = market_data.fetch_quote_detail(db, s, exchange)
        return {"ok": True, "quote": quote_data_to_dict(q, is_open), "market_cap_cr": s.market_cap_cr,
                "sector": s.sector, "industry": s.industry}
    except ProviderError as e:
        row = db.scalar(select(Quote).where(Quote.stock_id == s.id, Quote.exchange == exchange))
        from ..services.quote_service import quote_row_to_dict
        return {"ok": False, "error": f"Market data unavailable: {e}",
                "quote": quote_row_to_dict(row, is_open), "market_cap_cr": s.market_cap_cr,
                "sector": s.sector, "industry": s.industry}


@router.get("/{stock_id}/history")
def stock_history(stock_id: int, range: str = Query("1M", pattern="^(1D|1W|1M|3M|6M|1Y|5Y)$"),
                  exchange: str = Query("NSE", pattern="^(NSE|BSE)$"), db: Session = Depends(get_db)):
    s = _get_stock(db, stock_id)
    res = market_data.history(db, s, exchange, range)
    return {"range": range, "interval": res.interval, "source": res.source, "data_status": res.data_status,
            "note": res.note, "points": [{"t": iso(c.ts), "o": c.open, "h": c.high, "l": c.low, "c": c.close,
                                          "v": c.volume} for c in res.candles]}
