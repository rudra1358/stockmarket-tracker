"""
NSE public website provider (free, no account) + BSE public website for SENSEX
and BSE-only stocks.

!! Read this before relying on it !!
  * These are the JSON endpoints that nseindia.com's own web pages call. They are
    NOT an official API, have no SLA, change without notice, and NSE's terms of
    use restrict automated access. Use it for personal, low-frequency monitoring
    only. For a robust 24/7 setup use the official, free Angel One SmartAPI
    provider (see README).
  * Endpoints were verified against the maintained `nsepython` 2.101 and
    `nselib` 2.5.1 libraries (2026): `/api/quote-equity` and
    `/api/equity-stockIndices` are RETIRED; quotes now come from
    `/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData`.
  * Prices are the real exchange prices shown on nseindia.com (labelled LIVE),
    but we poll them, so they are as fresh as the poll interval (default 15s).
"""
from __future__ import annotations

import csv
import io
import logging
import re
import threading
import time
from datetime import date, datetime, time as time_, timedelta
from typing import Any, Iterable, Optional
from urllib.parse import quote as urlquote

from ...config import config
from .base import (
    EOD, LIVE, Candle, HistoryResult, IndexData, MarketDataProvider, MarketStatus,
    NotSupported, ProviderError, QuoteData, StockRef,
)
from .http_client import PoliteClient
from .market_hours import now_ist, parse_exchange_time, to_utc_naive

log = logging.getLogger(__name__)

NSE = "https://www.nseindia.com"
NSE_ARCHIVES = "https://nsearchives.nseindia.com"
BSE_API = "https://api.bseindia.com"

_nse_client: Optional[PoliteClient] = None
_bse_client: Optional[PoliteClient] = None
_client_lock = threading.Lock()


def nse_client() -> PoliteClient:
    global _nse_client
    with _client_lock:
        if _nse_client is None:
            _nse_client = PoliteClient(
                "nseindia.com",
                warmup_urls=[NSE + "/", NSE + "/market-data/live-equity-market"],
                min_interval=config.nse_min_request_interval,
            )
        return _nse_client


def bse_client() -> PoliteClient:
    global _bse_client
    with _client_lock:
        if _bse_client is None:
            _bse_client = PoliteClient(
                "bseindia.com",
                warmup_urls=["https://www.bseindia.com/"],
                min_interval=max(0.6, config.nse_min_request_interval),
                default_headers={"Origin": "https://www.bseindia.com", "Referer": "https://www.bseindia.com/"},
            )
        return _bse_client


# ----------------------------------------------------------------- parsing helpers
def num(v: Any) -> Optional[float]:
    """'1,234.50' / 1234.5 / '-' / None  ->  float | None"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(",", "").replace("₹", "").strip()
    if s in {"", "-", "--", "NA", "N/A", "null", "None"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def first(d: dict, *keys: str) -> Any:
    """First non-empty value among several possible key names."""
    for k in keys:
        if k in d and d[k] not in (None, "", "-"):
            return d[k]
    return None


def first_positive(*vals) -> Optional[float]:
    for v in vals:
        f = num(v)
        if f is not None and f > 0:
            return f
    return None


def find_key(obj: Any, names: Iterable[str], depth: int = 0) -> Any:
    """Search nested dicts/lists for the first key in `names` (case-insensitive)."""
    if depth > 4:
        return None
    lname = {n.lower() for n in names}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() in lname and v not in (None, ""):
                return v
        for v in obj.values():
            r = find_key(v, names, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj[:5]:
            r = find_key(v, names, depth + 1)
            if r is not None:
                return r
    return None


def parse_plain_date(value) -> Optional[date]:
    """'26-Jan-2026' / '2026-01-26' / '26-01-2026' -> date (no timezone shift)."""
    s = str(value or "").strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y", "%d %b %Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def norm_index_name(name: str) -> str:
    s = re.sub(r"[^A-Z0-9]", "", (name or "").upper())
    return s.replace("SMLCAP", "SMALLCAP").replace("MIDCAPSELECT", "MIDSELECT")


def parse_symbol_data(payload: dict, fetched_at: datetime) -> QuoteData:
    """Parse /api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData."""
    rows = payload.get("equityResponse") if isinstance(payload, dict) else None
    if not rows:
        raise ProviderError("NSE getSymbolData: no equityResponse in payload (unknown symbol or format change)")
    row = rows[0] or {}
    meta = row.get("metaData") or {}
    order = row.get("orderBook") or {}
    price = row.get("priceInfo") or {}
    trade = row.get("tradeInfo") or {}
    sec = row.get("secInfo") or {}

    ltp = first_positive(order.get("lastPrice"), meta.get("lastPrice"), price.get("lastPrice"), meta.get("closePrice"))
    if ltp is None:
        raise ProviderError("NSE getSymbolData: no last price in payload")
    ts = parse_exchange_time(find_key(payload, ("lastUpdateTime", "lastUpdatedTime", "timestamp", "tradeDate")))

    shares = num(first(sec, "issuedSize", "issuedCap")) or num(first(trade, "issuedSize"))
    mcap_cr = None
    if shares:
        mcap_cr = round(shares * ltp / 1e7, 2)
    elif num(trade.get("totalMarketCap")):
        # NSE reports market cap in ₹ lakhs -> crore
        mcap_cr = round(num(trade.get("totalMarketCap")) / 100, 2)
    volume = num(first(trade, "totalTradedVolume", "quantityTraded", "quantitytraded"))
    vwap = num(meta.get("averagePrice"))
    q = QuoteData(
        exchange="NSE", ltp=ltp, source="nse_public", data_status=LIVE, fetched_at=fetched_at,
        exchange_ts=ts, symbol=meta.get("symbol"), isin=meta.get("isinCode") or meta.get("isin"),
        open=num(meta.get("open")), high=num(meta.get("dayHigh")), low=num(meta.get("dayLow")),
        prev_close=num(meta.get("previousClose")), change=num(meta.get("change")),
        pchange=num(meta.get("pChange")), volume=volume,
        traded_value_cr=round(volume * vwap / 1e7, 2) if volume and vwap else None,
        week52_high=num(first(price, "yearHigh", "weekHigh")), week52_low=num(first(price, "yearLow", "weekLow")),
        market_cap_cr=mcap_cr, shares_outstanding=shares, company_name=meta.get("companyName"),
        sector=first(sec, "sector", "macro"), industry=first(sec, "basicIndustry", "industryInfo", "industry"),
    )
    return q.fill_derived()


def parse_all_indices(payload: dict, fetched_at: datetime) -> list[IndexData]:
    ts = parse_exchange_time(payload.get("timestamp")) if isinstance(payload, dict) else None
    out = []
    for r in (payload or {}).get("data", []):
        name = r.get("index") or r.get("indexName") or r.get("indexSymbol")
        last = num(r.get("last"))
        if not name or last is None:
            continue
        out.append(IndexData(
            name=name, ltp=last, source="nse_public", data_status=LIVE, fetched_at=fetched_at,
            change=num(r.get("variation")), pchange=num(r.get("percentChange")),
            open=num(r.get("open")), high=num(r.get("high")), low=num(r.get("low")),
            prev_close=num(r.get("previousClose")), week52_high=num(r.get("yearHigh")),
            week52_low=num(r.get("yearLow")), exchange_ts=ts,
        ))
    return out


def parse_stocks_traded(payload: dict, fetched_at: datetime) -> list[QuoteData]:
    """Parse /api/live-analysis-stocksTraded -> every stock traded today."""
    total = (payload or {}).get("total") or {}
    rows = total.get("data") or payload.get("data") or []
    ts = parse_exchange_time(first(total, "timestamp", "lastUpdateTime") or payload.get("timestamp"))
    best: dict[str, QuoteData] = {}
    for r in rows:
        sym = first(r, "symbol", "Symbol")
        ltp = first_positive(first(r, "lastPrice", "ltp", "ltP", "last"))
        if not sym or ltp is None:
            continue
        series = (first(r, "series", "Series") or "EQ").upper()
        q = QuoteData(
            exchange="NSE", ltp=ltp, source="nse_public", data_status=LIVE, fetched_at=fetched_at,
            exchange_ts=ts, symbol=str(sym).upper(), isin=first(r, "isin", "isinCode"),
            open=num(first(r, "open", "openPrice")), high=num(first(r, "dayHigh", "high", "highPrice")),
            low=num(first(r, "dayLow", "low", "lowPrice")), prev_close=num(first(r, "previousClose", "prevClose")),
            change=num(first(r, "change", "netChange")), pchange=num(first(r, "pchange", "pChange", "perChange")),
            volume=num(first(r, "totalTradedVolume", "tradedQuantity", "volume")),
            week52_high=num(first(r, "yearHigh", "high52")), week52_low=num(first(r, "yearLow", "low52")),
        )
        tv = num(first(r, "totalTradedValue", "turnover"))
        if tv is not None:
            q.traded_value_cr = round(tv / 100, 2)    # NSE live-analysis values are in ₹ lakhs
        mcap = num(first(r, "totalMarketCap", "marketCap"))
        if mcap is not None:
            q.market_cap_cr = round(mcap / 100, 2)    # ₹ lakhs -> crore
        q.fill_derived()
        # A symbol can trade in several series (EQ, BE, BZ...). Prefer EQ.
        if q.symbol not in best or series == "EQ":
            best[q.symbol] = q
    return list(best.values())


def parse_history_csv(text: str) -> list[Candle]:
    """Parse historicalOR/generateSecurityWiseHistoricalData CSV (daily rows)."""
    text = text.lstrip("\ufeff")
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        return []
    keys = [re.sub(r"[^a-z0-9]", "", h.lower()) for h in header]

    def col(*names):
        for n in names:
            if n in keys:
                return keys.index(n)
        return None

    i_date = col("date")
    i_series = col("series")
    i_open, i_high, i_low = col("openprice", "open"), col("highprice", "high"), col("lowprice", "low")
    i_close = col("closeprice", "close", "lastprice", "ltp")
    i_vol = col("totaltradedquantity", "volume", "totaltradedqty")
    if i_date is None or i_close is None:
        raise ProviderError(f"NSE history CSV: unexpected columns {header[:8]}")
    by_day: dict[str, tuple[str, Candle]] = {}
    for row in reader:
        if len(row) <= max(i_date, i_close):
            continue
        ts = parse_exchange_time(row[i_date].strip().strip('"'))
        close = num(row[i_close].strip().strip('"'))
        if ts is None or close is None:
            continue
        g = lambda i: num(row[i].strip().strip('"')) if i is not None and i < len(row) else None  # noqa: E731
        series = row[i_series].strip().strip('"').upper() if i_series is not None and i_series < len(row) else "EQ"
        c = Candle(ts=ts, open=g(i_open), high=g(i_high), low=g(i_low), close=close, volume=g(i_vol))
        key = ts.date().isoformat()
        if key not in by_day or series == "EQ":
            by_day[key] = (series, c)
    return sorted((c for _, c in by_day.values()), key=lambda c: c.ts)


def parse_bse_header(payload: dict, fetched_at: datetime) -> QuoteData:
    hdr = (payload or {}).get("Header") or {}
    cur = (payload or {}).get("CurrRate") or {}
    ltp = first_positive(cur.get("LTP"), hdr.get("LTP"))
    if ltp is None:
        raise ProviderError("BSE getScripHeaderData: no LTP")
    q = QuoteData(
        exchange="BSE", ltp=ltp, source="bse_public", data_status=LIVE, fetched_at=fetched_at,
        exchange_ts=parse_exchange_time(first(hdr, "Ason", "AsOn", "UpdTime")),
        open=num(hdr.get("Open")), high=num(hdr.get("High")), low=num(hdr.get("Low")),
        prev_close=num(hdr.get("PrevClose")), change=num(cur.get("Chg")), pchange=num(cur.get("PcChg")),
    )
    return q.fill_derived()


def parse_bse_sensex(payload: Any, fetched_at: datetime) -> list[IndexData]:
    rows = payload if isinstance(payload, list) else (
        (payload or {}).get("Table") or (payload or {}).get("Data") or (payload or {}).get("data") or [payload])
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        name = (r.get("indxnm") or r.get("IndexName") or "").strip()
        ltp = num(r.get("ltp"))
        if not name or ltp is None:
            continue
        out.append(IndexData(
            # the live feed names the row "SenSexValue"
            name="SENSEX" if "SENSEX" in name.upper() else name.upper(),
            ltp=ltp, source="bse_public", data_status=LIVE, fetched_at=fetched_at,
            change=num(r.get("chg")), pchange=num(r.get("perchg")), open=num(r.get("I_open")),
            high=num(r.get("High")), low=num(r.get("Low")), prev_close=num(r.get("Prev_Close")),
            exchange_ts=parse_exchange_time(r.get("dttm")),
        ))
    return out


# ----------------------------------------------------------------- provider
RANGE_DAYS = {"1W": 8, "1M": 31, "3M": 92, "6M": 183, "1Y": 366, "5Y": 365 * 5 + 2}


class NsePublicProvider(MarketDataProvider):
    name = "nse_public"
    label = "NSE/BSE public website (free, unofficial, polled)"
    nominal_status = LIVE
    supports_bulk_snapshot = True

    def __init__(self):
        self._snapshot: list[QuoteData] = []
        self._snapshot_at = 0.0
        self._snapshot_broken_until = 0.0
        self._snap_lock = threading.Lock()

    # ---- quotes --------------------------------------------------------
    def _symbol_data(self, symbol: str) -> QuoteData:
        url = (f"{NSE}/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData"
               f"&marketType=N&series=EQ&symbol={urlquote(symbol.upper())}")
        payload = nse_client().get_json(url, referer=f"{NSE}/get-quote/equity/{urlquote(symbol.upper())}")
        return parse_symbol_data(payload, to_utc_naive(now_ist()))

    def _bse_quote(self, code: str) -> QuoteData:
        payload = bse_client().get_json(f"{BSE_API}/BseIndiaAPI/api/getScripHeaderData/w",
                                        params={"Debtflag": "", "scripcode": code, "seriesid": ""})
        return parse_bse_header(payload, to_utc_naive(now_ist()))

    def get_quote_detail(self, ref: StockRef, exchange: str) -> QuoteData:
        if exchange == "BSE":
            if not ref.bse_code:
                raise ProviderError("Stock has no BSE code")
            q = self._bse_quote(ref.bse_code)
        else:
            if not ref.nse_symbol:
                raise ProviderError("Stock has no NSE symbol")
            q = self._symbol_data(ref.nse_symbol)
        q.stock_id = ref.stock_id
        return q

    def get_quotes(self, refs: list[StockRef], exchange: str) -> dict[int, QuoteData]:
        out: dict[int, QuoteData] = {}
        remaining = list(refs)
        if exchange == "NSE" and len(refs) > 2:
            # one bulk request instead of N single requests (kinder to NSE)
            try:
                snap = {q.symbol: q for q in self.get_market_snapshot(max_age=10)}
                still = []
                for r in remaining:
                    q = snap.get((r.nse_symbol or "").upper())
                    if q:
                        out[r.stock_id] = QuoteData(**{**q.to_dict(), "stock_id": r.stock_id})
                    else:
                        still.append(r)
                remaining = still
            except ProviderError as e:
                log.info("NSE snapshot unavailable (%s) - falling back to per-symbol quotes", e)
        for r in remaining:
            try:
                out[r.stock_id] = self.get_quote_detail(r, exchange)
            except ProviderError as e:
                log.warning("quote failed for %s/%s: %s", r.nse_symbol or r.bse_code, exchange, e)
        return out

    def get_market_snapshot(self, max_age: float = 0) -> list[QuoteData]:
        with self._snap_lock:
            now = time.monotonic()
            if max_age and self._snapshot and now - self._snapshot_at <= max_age:
                return self._snapshot
            if now < self._snapshot_broken_until:
                raise ProviderError("stocksTraded endpoint recently failed; using per-symbol quotes")
            try:
                payload = nse_client().get_json(f"{NSE}/api/live-analysis-stocksTraded",
                                                referer=f"{NSE}/market-data/stocks-traded")
                quotes = parse_stocks_traded(payload, to_utc_naive(now_ist()))
                if len(quotes) < 50:
                    raise ProviderError(f"stocksTraded returned only {len(quotes)} rows (format change?)")
            except ProviderError:
                self._snapshot_broken_until = now + 600
                raise
            self._snapshot, self._snapshot_at = quotes, now
            return quotes

    # ---- indices -------------------------------------------------------
    def get_indices(self, names: list[str]) -> list[IndexData]:
        wanted = {norm_index_name(n): n for n in names}
        out: list[IndexData] = []
        errors = []
        if any(k != "SENSEX" for k in wanted):
            try:
                payload = nse_client().get_json(f"{NSE}/api/allIndices", referer=f"{NSE}/market-data/live-market-indices")
                for idx in parse_all_indices(payload, to_utc_naive(now_ist())):
                    key = norm_index_name(idx.name)
                    if key in wanted:
                        idx.name = wanted[key]
                        out.append(idx)
            except ProviderError as e:
                errors.append(str(e))
        if "SENSEX" in wanted:
            try:
                payload = bse_client().get_json(f"{BSE_API}/RealTimeBseIndiaAPI/api/GetSensexData/w")
                for idx in parse_bse_sensex(payload, to_utc_naive(now_ist())):
                    if norm_index_name(idx.name) == "SENSEX":
                        idx.name = "SENSEX"
                        out.append(idx)
            except ProviderError as e:
                errors.append(str(e))
        if not out and errors:
            raise ProviderError("; ".join(errors))
        return out

    # ---- market status -------------------------------------------------
    def get_market_status(self) -> MarketStatus:
        payload = nse_client().get_json(f"{NSE}/api/marketStatus", referer=NSE + "/")
        for m in payload.get("marketState", []):
            if (m.get("market") or "").lower().startswith("capital market"):
                st = (m.get("marketStatus") or "").strip()
                is_open = st.lower() == "open"
                return MarketStatus(is_open=is_open, status="Open" if is_open else (st or "Closed").title(),
                                    message=m.get("marketStatusMessage") or st, source="nse_public",
                                    trade_date=m.get("tradeDate"))
        raise ProviderError("NSE marketStatus: Capital Market entry not found")

    # ---- history -------------------------------------------------------
    def get_history(self, ref: StockRef, exchange: str, range_key: str) -> HistoryResult:
        if range_key == "1D":
            raise NotSupported("NSE public site has no verified intraday endpoint")
        if exchange == "BSE" or not ref.nse_symbol:
            raise NotSupported("Daily history from the public site is available for NSE symbols only")
        days = RANGE_DAYS.get(range_key, 366)
        end = now_ist().date()
        start = end - timedelta(days=days)
        candles: list[Candle] = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, chunk_start + timedelta(days=364))
            url = (f"{NSE}/api/historicalOR/generateSecurityWiseHistoricalData?from={chunk_start:%d-%m-%Y}"
                   f"&to={chunk_end:%d-%m-%Y}&symbol={urlquote(ref.nse_symbol)}&type=priceVolume&series=ALL&csv=true")
            text = nse_client().get_text(url, referer=f"{NSE}/report-detail/eq_security")
            candles.extend(parse_history_csv(text))
            chunk_start = chunk_end + timedelta(days=1)
        uniq = {c.ts: c for c in candles}
        return HistoryResult(candles=[uniq[k] for k in sorted(uniq)], interval="1d", source="nse_public",
                             data_status="HISTORICAL", note="Daily closes from NSE historical reports")

    # ---- extras used by the app ---------------------------------------
    def fetch_trading_holidays(self) -> list[dict]:
        payload = nse_client().get_json(f"{NSE}/api/holiday-master?type=trading",
                                        referer=f"{NSE}/resources/exchange-communication-holidays")
        rows = payload.get("CM") or payload.get("cm") or []
        out = []
        for r in rows:
            d = parse_plain_date(r.get("tradingDate"))
            if d:
                out.append({"date": d.isoformat(), "description": r.get("description", "")})
        return out

    def fetch_bhavcopy(self, max_back_days: int = 7) -> tuple[date, list[QuoteData]]:
        """Full end-of-day price file for every NSE security (latest trading day)."""
        d = now_ist().date()
        last_err = None
        for _ in range(max_back_days):
            url = f"{NSE_ARCHIVES}/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"
            try:
                text = nse_client().get_text(url, referer=NSE + "/all-reports")
                quotes = parse_bhavcopy(text)
                if quotes:
                    return d, quotes
            except ProviderError as e:
                last_err = e
            d -= timedelta(days=1)
        raise ProviderError(f"No NSE bhavcopy found in the last {max_back_days} days ({last_err})")

    def diagnostics(self, ref: Optional[StockRef] = None) -> dict:
        out: dict = {"provider": self.name, "nse_client": nse_client().circuit_state(),
                     "bse_client": bse_client().circuit_state()}
        if ref and ref.nse_symbol:
            url = (f"{NSE}/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData"
                   f"&marketType=N&series=EQ&symbol={urlquote(ref.nse_symbol)}")
            try:
                raw = nse_client().get_json(url, referer=f"{NSE}/get-quote/equity/{ref.nse_symbol}")
                out["raw_symbol_data"] = raw
                out["parsed"] = parse_symbol_data(raw, to_utc_naive(now_ist())).to_dict()
            except Exception as e:  # noqa: BLE001
                out["error"] = str(e)
        return out


def parse_bhavcopy(text: str) -> list[QuoteData]:
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    reader.fieldnames = [f.strip().upper() for f in (reader.fieldnames or [])]
    if "SYMBOL" not in reader.fieldnames or "CLOSE_PRICE" not in reader.fieldnames:
        return []
    best: dict[str, QuoteData] = {}
    for row in reader:
        row = {k: (v or "").strip() for k, v in row.items() if k}
        series = row.get("SERIES", "")
        if series not in {"EQ", "BE", "BZ", "SM", "ST", "SZ"}:
            continue
        close = num(row.get("CLOSE_PRICE"))
        if not close:
            continue
        d = parse_plain_date(row.get("DATE1"))
        # stamp the closing price at 15:30 IST of that trading day
        ts = to_utc_naive(datetime.combine(d, time_(15, 30))) if d else None
        q = QuoteData(
            exchange="NSE", ltp=close, source="nse_bhavcopy", data_status=EOD,
            fetched_at=to_utc_naive(now_ist()), exchange_ts=ts, symbol=row["SYMBOL"].upper(),
            open=num(row.get("OPEN_PRICE")), high=num(row.get("HIGH_PRICE")), low=num(row.get("LOW_PRICE")),
            prev_close=num(row.get("PREV_CLOSE")), volume=num(row.get("TTL_TRD_QNTY")),
            traded_value_cr=round(num(row.get("TURNOVER_LACS")) / 100, 2) if num(row.get("TURNOVER_LACS")) else None,
        ).fill_derived()
        if q.symbol not in best or series == "EQ":
            best[q.symbol] = q
    return list(best.values())
