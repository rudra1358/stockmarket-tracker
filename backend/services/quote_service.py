"""
Market data service: the ONLY place the rest of the app gets prices from.

Responsibilities
  * pick the provider (settings/env) and fall back to the next one on failure
  * persist every quote into the `quotes` table with source + freshness
  * small in-memory caches so the website doesn't hammer the exchange
  * market status (open/closed) including the NSE holiday calendar
  * chart history (+ 1-day chart from ticks recorded by the monitor)
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..config import config
from ..models import (
    DEFAULT_USER_ID, IndexQuote, PriceTick, Quote, Stock, UserSettings, get_state, set_state, utcnow,
)
from .market_data.base import (
    EOD, SIMULATED, HistoryResult, IndexData, MarketStatus, NotSupported, ProviderError, QuoteData, StockRef,
)
from .market_data.market_hours import IST, now_ist, session_state
from .market_data.registry import PROVIDER_INFO, get_provider_instance, provider_chain, resolve_provider_name

log = logging.getLogger(__name__)

DASHBOARD_INDICES = ["NIFTY 50", "NIFTY NEXT 50", "NIFTY BANK", "SENSEX", "NIFTY IT",
                     "NIFTY MIDCAP 100", "NIFTY SMALLCAP 100"]


class _TTLCache:
    def __init__(self):
        self._d: dict = {}
        self._lock = threading.Lock()

    def get(self, key, max_age: float):
        with self._lock:
            v = self._d.get(key)
            if v and time.monotonic() - v[0] <= max_age:
                return v[1]
        return None

    def put(self, key, value):
        with self._lock:
            self._d[key] = (time.monotonic(), value)


class MarketDataService:
    def __init__(self):
        self._cache = _TTLCache()
        self.last_errors: dict[str, str] = {}

    def clear_cache(self) -> None:
        self._cache = _TTLCache()

    # ---------------------------------------------------------------- provider
    def provider_name(self, db: Session) -> str:
        s = db.get(UserSettings, DEFAULT_USER_ID)
        return resolve_provider_name(s.data_provider if s and s.data_provider else None)

    def chain(self, db: Session):
        return provider_chain(self.provider_name(db))

    def is_simulated(self, db: Session) -> bool:
        return self.provider_name(db) == "simulated"

    # ---------------------------------------------------------------- quotes
    def fetch_quotes(self, db: Session, stocks: list[Stock], exchange: str) -> dict[int, QuoteData]:
        """Fetch fresh quotes from the provider chain and persist them."""
        if not stocks:
            return {}
        refs = [StockRef.from_model(s) for s in stocks]
        got: dict[int, QuoteData] = {}
        for prov in self.chain(db):
            missing = [r for r in refs if r.stock_id not in got]
            if not missing:
                break
            try:
                res = prov.get_quotes(missing, exchange)
                got.update(res)
                self.last_errors.pop(f"quotes:{prov.name}", None)
            except ProviderError as e:
                self.last_errors[f"quotes:{prov.name}"] = str(e)
                log.warning("provider %s failed for %d quotes: %s", prov.name, len(missing), e)
        self.persist_quotes(db, got.values())
        return got

    def fetch_quote_detail(self, db: Session, stock: Stock, exchange: str) -> QuoteData:
        key = ("detail", stock.id, exchange)
        cached = self._cache.get(key, 5)
        if cached:
            return cached
        ref = StockRef.from_model(stock)
        errors = []
        for prov in self.chain(db):
            try:
                q = prov.get_quote_detail(ref, exchange)
                q.stock_id = stock.id
                self.persist_quotes(db, [q])
                self._enrich_stock(stock, q)
                db.commit()
                self._cache.put(key, q)
                return q
            except ProviderError as e:
                errors.append(f"{prov.name}: {e}")
        raise ProviderError("; ".join(errors) or "no provider available")

    @staticmethod
    def _enrich_stock(stock: Stock, q: QuoteData) -> None:
        if q.shares_outstanding and not stock.shares_outstanding:
            stock.shares_outstanding = q.shares_outstanding
        if q.market_cap_cr:
            stock.market_cap_cr = q.market_cap_cr
        if q.industry and not stock.industry:
            stock.industry = q.industry
        if (not stock.sector or stock.sector == "Others") and (q.sector or q.industry):
            from .universe import map_sector
            stock.sector = map_sector(q.sector, q.industry)

    def persist_quotes(self, db: Session, quotes: Iterable[QuoteData], only_if_newer: bool = False) -> int:
        quotes = [q for q in quotes if q.stock_id is not None and q.ltp]
        if not quotes:
            return 0
        ids = {q.stock_id for q in quotes}
        existing = {(r.stock_id, r.exchange): r for r in db.scalars(select(Quote).where(Quote.stock_id.in_(ids)))}
        n = 0
        for q in quotes:
            row = existing.get((q.stock_id, q.exchange))
            if row is not None and only_if_newer:
                # never overwrite a live quote with an older end-of-day one
                if row.data_status != EOD and row.exchange_ts and q.exchange_ts and row.exchange_ts >= q.exchange_ts:
                    continue
            if row is None:
                row = Quote(stock_id=q.stock_id, exchange=q.exchange)
                db.add(row)
                existing[(q.stock_id, q.exchange)] = row
            for f in ("ltp", "open", "high", "low", "prev_close", "change", "pchange", "volume", "traded_value_cr",
                      "week52_high", "week52_low", "source", "data_status", "exchange_ts", "fetched_at"):
                v = getattr(q, f)
                if v is not None or f in ("change", "pchange"):
                    setattr(row, f, v)
            if q.market_cap_cr:
                row.market_cap_cr = q.market_cap_cr
            n += 1
        db.flush()
        return n

    # ---------------------------------------------------------------- snapshot / EOD
    def refresh_snapshot(self, db: Session) -> dict:
        """Bulk-refresh prices for the whole market (companies page, gainers/losers)."""
        for prov in self.chain(db):
            if not prov.supports_bulk_snapshot:
                continue
            try:
                quotes = prov.get_market_snapshot()
            except ProviderError as e:
                self.last_errors[f"snapshot:{prov.name}"] = str(e)
                continue
            sym_to_id = dict(db.execute(select(Stock.nse_symbol, Stock.id).where(Stock.nse_symbol.is_not(None))).all())
            for q in quotes:
                q.stock_id = sym_to_id.get((q.symbol or "").upper())
            n = self.persist_quotes(db, quotes)
            set_state(db, "snapshot", {"at": utcnow().isoformat() + "Z", "provider": prov.name, "count": n})
            db.commit()
            self.last_errors.pop(f"snapshot:{prov.name}", None)
            return {"provider": prov.name, "count": n}
        if self.is_simulated(db):
            return self._simulated_snapshot(db)
        return {"provider": None, "count": 0, "error": "no bulk snapshot available"}

    def _simulated_snapshot(self, db: Session) -> dict:
        stocks = list(db.scalars(select(Stock).where(Stock.nse_symbol.is_not(None)).limit(400)))
        n = len(self.fetch_quotes(db, stocks, "NSE"))
        db.commit()
        return {"provider": "simulated", "count": n}

    def load_bhavcopy(self, db: Session) -> dict:
        """End-of-day prices for EVERY NSE stock (labelled EOD)."""
        prov = get_provider_instance("nse_public")
        d, quotes = prov.fetch_bhavcopy()
        sym_to_id = dict(db.execute(select(Stock.nse_symbol, Stock.id).where(Stock.nse_symbol.is_not(None))).all())
        for q in quotes:
            q.stock_id = sym_to_id.get(q.symbol)
        n = self.persist_quotes(db, quotes, only_if_newer=True)
        set_state(db, "bhavcopy", {"date": d.isoformat(), "count": n, "at": utcnow().isoformat() + "Z"})
        db.commit()
        return {"date": d.isoformat(), "count": n}

    # ---------------------------------------------------------------- indices
    def get_indices(self, db: Session, max_age: float = 15) -> list[IndexQuote]:
        cached = self._cache.get("indices", max_age)
        if cached is None:
            got: dict[str, IndexData] = {}
            for prov in self.chain(db):
                missing = [n for n in DASHBOARD_INDICES if n not in got]
                if not missing:
                    break
                try:
                    for idx in prov.get_indices(missing):
                        got.setdefault(idx.name, idx)
                    self.last_errors.pop(f"indices:{prov.name}", None)
                except ProviderError as e:
                    self.last_errors[f"indices:{prov.name}"] = str(e)
            for idx in got.values():
                row = db.get(IndexQuote, idx.name) or IndexQuote(name=idx.name)
                for f in ("ltp", "change", "pchange", "open", "high", "low", "prev_close", "week52_high",
                          "week52_low", "source", "data_status", "exchange_ts", "fetched_at"):
                    setattr(row, f, getattr(idx, f))
                db.merge(row)
            db.commit()
            self._cache.put("indices", True)
        rows = {r.name: r for r in db.scalars(select(IndexQuote))}
        return [rows[n] for n in DASHBOARD_INDICES if n in rows]

    # ---------------------------------------------------------------- market status
    def holidays(self, db: Session) -> set[date]:
        year = now_ist().year
        st = get_state(db, "holidays") or {}
        fresh = st.get("year") == year and st.get("fetched", "") >= (utcnow() - timedelta(days=3)).isoformat()
        if not fresh and not self._cache.get("holiday_attempt", 3600):
            self._cache.put("holiday_attempt", True)
            try:
                rows = get_provider_instance("nse_public").fetch_trading_holidays()
                st = {"year": year, "fetched": utcnow().isoformat(), "dates": rows}
                set_state(db, "holidays", st)
                db.commit()
            except ProviderError as e:
                self.last_errors["holidays"] = str(e)
        out = set()
        for r in st.get("dates", []):
            try:
                out.add(date.fromisoformat(r["date"]))
            except (KeyError, ValueError):
                pass
        return out

    def market_status(self, db: Session) -> dict:
        cached = self._cache.get("market_status", 60)
        if cached:
            return cached
        sched = session_state(holidays=set() if self.is_simulated(db) else self.holidays(db))
        result = {**sched, "source": "schedule", "simulated": False}
        if self.is_simulated(db):
            ms: MarketStatus = get_provider_instance("simulated").get_market_status()
            result = {**sched, "is_open": True, "status": "Open", "message": ms.message, "source": "simulated",
                      "simulated": True}
        else:
            try:
                ms = get_provider_instance("nse_public").get_market_status()
                result.update({"is_open": ms.is_open, "status": ms.status, "message": ms.message,
                               "source": "nse_public", "trade_date": ms.trade_date})
                self.last_errors.pop("market_status", None)
            except ProviderError as e:
                self.last_errors["market_status"] = str(e)
        result["checked_at"] = utcnow().isoformat() + "Z"
        self._cache.put("market_status", result)
        return result

    # ---------------------------------------------------------------- history
    def history(self, db: Session, stock: Stock, exchange: str, range_key: str) -> HistoryResult:
        key = ("hist", stock.id, exchange, range_key, self.provider_name(db))
        max_age = 60 if range_key in ("1D", "1W") else 6 * 3600
        cached = self._cache.get(key, max_age)
        if cached:
            return cached
        ref = StockRef.from_model(stock)
        errors = []
        for prov in self.chain(db):
            try:
                res = prov.get_history(ref, exchange, range_key)
                if res.candles:
                    self._cache.put(key, res)
                    return res
            except NotSupported as e:
                errors.append(f"{prov.name}: {e}")
            except ProviderError as e:
                errors.append(f"{prov.name}: {e}")
        if range_key == "1D":
            res = self._history_from_ticks(db, stock, exchange)
            if res.candles:
                return res
        return HistoryResult(candles=[], interval="", source="none", data_status="UNAVAILABLE",
                             note="; ".join(errors) or "No history available")

    def _history_from_ticks(self, db: Session, stock: Stock, exchange: str) -> HistoryResult:
        ticks =db.scalars(select(PriceTick).where(PriceTick.stock_id == stock.id, PriceTick.exchange == exchange,
                                                   PriceTick.ts >= utcnow() - timedelta(hours=20))
                           .order_by(PriceTick.ts)).all()
        from .market_data.base import Candle
        candles = [Candle(ts=t.ts, open=None, high=None, low=None, close=t.price) for t in ticks]
        src = ticks[-1].source if ticks else "none"
        return HistoryResult(candles=candles, interval="tick", source=src,
                             data_status=SIMULATED if src == "simulated" else "LIVE",
                             note="Intraday line built from prices this server recorded while monitoring "
                                  "(the free NSE source has no intraday chart endpoint). "
                                  "Add the stock to your watchlist or an alert to record it.")

    def record_ticks(self, db: Session, quotes: Iterable[QuoteData]) -> None:
        for q in quotes:
            if q.stock_id and q.ltp:
                db.add(PriceTick(stock_id=q.stock_id, exchange=q.exchange, price=q.ltp, source=q.source,
                                 ts=q.exchange_ts or q.fetched_at))

    def prune_ticks(self, db: Session, keep_days: int = 3) -> None:
        db.execute(delete(PriceTick).where(PriceTick.ts < utcnow() - timedelta(days=keep_days)))

    # ---------------------------------------------------------------- presentation
    def display_status(self, data_status: str, fetched_at: Optional[datetime], market_open: bool) -> str:
        """What the UI badge should say. Never shows LIVE for old or end-of-day data."""
        if data_status in (SIMULATED, EOD):
            return data_status
        if not market_open:
            return "CLOSED"     # last traded price of the session
        if fetched_at is None or (utcnow() - fetched_at).total_seconds() > config.stale_after_sec:
            return "STALE"
        return data_status

    def provider_overview(self, db: Session) -> dict:
        active = self.provider_name(db)
        prov = get_provider_instance(active)
        return {
            "active": active, "label": prov.label, "info": PROVIDER_INFO.get(active, {}),
            "configured_env": config.market_data_provider,
            "available": {k: {**v, "configured": (k != "angelone") or config.configured_integrations()["angelone"]}
                          for k, v in PROVIDER_INFO.items()},
            "errors": dict(self.last_errors),
        }


market_data = MarketDataService()


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat(timespec="seconds") + "Z" if dt else None


def quote_row_to_dict(q: Optional[Quote], market_open: bool) -> Optional[dict]:
    if q is None:
        return None
    return {
        "exchange": q.exchange, "ltp": q.ltp, "open": q.open, "high": q.high, "low": q.low,
        "prev_close": q.prev_close, "change": q.change, "pchange": q.pchange, "volume": q.volume,
        "traded_value_cr": q.traded_value_cr, "week52_high": q.week52_high, "week52_low": q.week52_low,
        "market_cap_cr": q.market_cap_cr, "source": q.source, "data_status": q.data_status,
        "display_status": market_data.display_status(q.data_status, q.fetched_at, market_open),
        "exchange_ts": iso(q.exchange_ts), "fetched_at": iso(q.fetched_at),
    }


def quote_data_to_dict(q: QuoteData, market_open: bool) -> dict:
    d = q.to_dict()
    d["display_status"] = market_data.display_status(q.data_status, q.fetched_at, market_open)
    d["exchange_ts"] = iso(q.exchange_ts)
    d["fetched_at"] = iso(q.fetched_at)
    return d
