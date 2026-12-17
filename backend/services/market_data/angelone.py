"""
Angel One SmartAPI provider  -  RECOMMENDED for reliable, free, legitimate live data.

Cost: free for Angel One account holders (opening the account is free).
Why it suits a 24/7 alert server: login uses a TOTP (authenticator) secret, so the
server can log itself in every day without you - unlike Upstox, whose token
needs a manual browser login daily.

Routes (from the official `smartapi-python` SDK 1.5.5):
  POST /rest/auth/angelbroking/user/v1/loginByPassword   {clientcode, password(PIN), totp}
  POST /rest/secure/angelbroking/market/v1/quote          {mode, exchangeTokens}  <= 50 tokens, ~1 req/s
  POST /rest/secure/angelbroking/historical/v1/getCandleData
Instrument tokens come from Angel's public scrip master file (downloaded daily).
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import httpx

from ...config import DATA_DIR, config
from .base import (
    LIVE, Candle, HistoryResult, IndexData, MarketDataProvider, ProviderError,
    ProviderUnavailable, QuoteData, StockRef,
)
from .market_hours import IST, now_ist, parse_exchange_time, to_utc_naive
from .nse_public import first, norm_index_name, num

log = logging.getLogger(__name__)

ROOT = "https://apiconnect.angelone.in"
SCRIP_MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
SCRIP_MASTER_FILE = DATA_DIR / "angel_scrip_master.json"

INDEX_ALIASES = {
    "NIFTY 50": ["NIFTY50", "NIFTY"],
    "NIFTY NEXT 50": ["NIFTYNEXT50", "NIFTYNXT50"],
    "NIFTY BANK": ["NIFTYBANK", "BANKNIFTY"],
    "NIFTY IT": ["NIFTYIT"],
    "NIFTY MIDCAP 100": ["NIFTYMIDCAP100", "NIFTYMIDCAP"],
    "NIFTY SMALLCAP 100": ["NIFTYSMALLCAP100"],
    "SENSEX": ["SENSEX"],
}

# (interval name, max days per request) per chart range
RANGE_PLAN = {
    "1D": ("ONE_MINUTE", 1, "1m"),
    "1W": ("FIFTEEN_MINUTE", 8, "15m"),
    "1M": ("ONE_HOUR", 31, "1h"),
    "3M": ("ONE_DAY", 92, "1d"),
    "6M": ("ONE_DAY", 183, "1d"),
    "1Y": ("ONE_DAY", 366, "1d"),
    "5Y": ("ONE_DAY", 365 * 5 + 2, "1d"),
}


def download_scrip_master(force: bool = False) -> Path:
    """Angel's public instrument list (no login needed). Cached for 20 hours."""
    if (not force and SCRIP_MASTER_FILE.exists()
            and time.time() - SCRIP_MASTER_FILE.stat().st_mtime < 20 * 3600):
        return SCRIP_MASTER_FILE
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SCRIP_MASTER_FILE.with_suffix(".tmp")
    with httpx.stream("GET", SCRIP_MASTER_URL, timeout=120, follow_redirects=True) as r:
        if r.status_code != 200:
            raise ProviderError(f"Angel scrip master download failed: HTTP {r.status_code}")
        with open(tmp, "wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
    tmp.replace(SCRIP_MASTER_FILE)
    return SCRIP_MASTER_FILE


def load_equity_tokens(path: Path) -> dict:
    """Return {'nse': {SYMBOL: token}, 'bse': {scripcode: token}, 'index': {(exch, NORMNAME): token}}."""
    rows = json.loads(path.read_text(encoding="utf-8"))
    nse, bse, idx = {}, {}, {}
    for r in rows:
        seg = r.get("exch_seg")
        itype = (r.get("instrumenttype") or "").upper()
        sym = (r.get("symbol") or "").upper()
        tok = str(r.get("token") or "")
        if not tok:
            continue
        if itype == "AMXIDX" and seg in ("NSE", "BSE"):
            idx[(seg, norm_index_name(r.get("name") or sym))] = tok
            idx[(seg, norm_index_name(sym))] = tok
        elif seg == "NSE" and sym.endswith("-EQ"):
            nse[sym[:-3]] = tok
        elif seg == "BSE" and itype == "" and tok.isdigit():
            bse[tok] = tok           # on BSE the token IS the scrip code
    return {"nse": nse, "bse": bse, "index": idx}


class AngelOneProvider(MarketDataProvider):
    name = "angelone"
    label = "Angel One SmartAPI (official, free with account, live)"
    nominal_status = LIVE
    supports_bulk_snapshot = True

    def __init__(self):
        self._lock = threading.Lock()
        self._jwt: Optional[str] = None
        self._login_at = 0.0
        self._last_call = 0.0
        self._http = httpx.Client(base_url=ROOT, timeout=20)
        self._tokens: Optional[dict] = None
        self.last_error: Optional[str] = None

    def is_configured(self) -> bool:
        return config.configured_integrations()["angelone"]

    # ---- auth ----------------------------------------------------------
    def _headers(self, auth: bool = True) -> dict:
        h = {
            "Content-Type": "application/json", "Accept": "application/json",
            "X-UserType": "USER", "X-SourceID": "WEB",
            "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": "127.0.0.1",
            "X-MACAddress": "00:00:00:00:00:00", "X-PrivateKey": config.angel_api_key,
        }
        if auth and self._jwt:
            h["Authorization"] = f"Bearer {self._jwt}"
        return h

    def _login(self):
        if not self.is_configured():
            raise ProviderUnavailable("Angel One credentials missing in .env (ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_PIN, ANGEL_TOTP_SECRET)")
        import pyotp
        totp = pyotp.TOTP(config.angel_totp_secret.replace(" ", "")).now()
        r = self._http.post("/rest/auth/angelbroking/user/v1/loginByPassword", headers=self._headers(auth=False),
                            json={"clientcode": config.angel_client_code, "password": config.angel_pin, "totp": totp})
        data = self._json(r)
        if not data.get("status") or not (data.get("data") or {}).get("jwtToken"):
            raise ProviderError(f"Angel One login failed: {data.get('message')} ({data.get('errorcode')})")
        self._jwt = data["data"]["jwtToken"]
        self._login_at = time.time()
        log.info("Angel One login OK")

    @staticmethod
    def _json(r: httpx.Response) -> dict:
        try:
            return r.json()
        except ValueError as e:
            raise ProviderError(f"Angel One: non-JSON response HTTP {r.status_code}: {r.text[:120]!r}") from e

    def _post(self, path: str, body: dict, min_gap: float = 1.05) -> dict:
        with self._lock:
            # sessions are valid for the trading day; re-login every 6h to be safe
            if not self._jwt or time.time() - self._login_at > 6 * 3600:
                self._login()
            for attempt in (1, 2):
                gap = min_gap - (time.monotonic() - self._last_call)
                if gap > 0:
                    time.sleep(gap)
                self._last_call = time.monotonic()
                try:
                    r = self._http.post(path, headers=self._headers(), json=body)
                except httpx.HTTPError as e:
                    self.last_error = str(e)
                    raise ProviderError(f"Angel One network error: {e}") from e
                data = self._json(r) if r.content else {}
                code = (data or {}).get("errorcode") or ""
                if r.status_code in (401, 403) or code in ("AG8001", "AG8002", "AG8003", "AB1010"):
                    if attempt == 1:
                        if r.status_code == 403 and "rate" in str(data).lower():
                            time.sleep(2)
                        else:
                            self._login()
                        continue
                if r.status_code != 200 or not data.get("status", False):
                    self.last_error = f"HTTP {r.status_code} {data.get('message')} {code}"
                    raise ProviderError(f"Angel One {path}: {self.last_error}")
                self.last_error = None
                return data
        raise ProviderError("Angel One: request failed")  # pragma: no cover

    # ---- tokens --------------------------------------------------------
    def tokens(self) -> dict:
        if self._tokens is None:
            try:
                self._tokens = load_equity_tokens(download_scrip_master())
            except (OSError, ValueError, httpx.HTTPError) as e:
                raise ProviderError(f"Angel scrip master unavailable: {e}") from e
        return self._tokens

    def _token_for(self, ref: StockRef, exchange: str) -> Optional[str]:
        if exchange == "NSE":
            return ref.angel_token_nse or (self.tokens()["nse"].get((ref.nse_symbol or "").upper()) if ref.nse_symbol else None)
        return ref.angel_token_bse or (self.tokens()["bse"].get(ref.bse_code or "") if ref.bse_code else None)

    # ---- quotes --------------------------------------------------------
    @staticmethod
    def parse_quote_row(row: dict, fetched_at: datetime) -> QuoteData:
        ltp = num(row.get("ltp"))
        if ltp is None:
            raise ProviderError("Angel quote row without ltp")
        q = QuoteData(
            exchange=row.get("exchange", "NSE"), ltp=ltp, source="angelone", data_status=LIVE,
            fetched_at=fetched_at, exchange_ts=parse_exchange_time(first(row, "exchFeedTime", "exchTradeTime")),
            symbol=row.get("tradingSymbol"), open=num(row.get("open")), high=num(row.get("high")),
            low=num(row.get("low")), prev_close=num(row.get("close")), change=num(row.get("netChange")),
            pchange=num(row.get("percentChange")), volume=num(row.get("tradeVolume")),
            week52_high=num(row.get("52WeekHigh")), week52_low=num(row.get("52WeekLow")),
        )
        avg = num(row.get("avgPrice"))
        if q.volume and avg:
            q.traded_value_cr = round(q.volume * avg / 1e7, 2)
        return q.fill_derived()

    def _quote_tokens(self, exchange: str, tokens: list[str]) -> dict[str, QuoteData]:
        out: dict[str, QuoteData] = {}
        for i in range(0, len(tokens), 50):
            batch = tokens[i:i + 50]
            data = self._post("/rest/secure/angelbroking/market/v1/quote/",
                              {"mode": "FULL", "exchangeTokens": {exchange: batch}})
            fetched = to_utc_naive(now_ist())
            for row in (data.get("data") or {}).get("fetched") or []:
                try:
                    out[str(row.get("symbolToken"))] = self.parse_quote_row(row, fetched)
                except ProviderError:
                    continue
        return out

    def get_quotes(self, refs: list[StockRef], exchange: str) -> dict[int, QuoteData]:
        tok_to_ids: dict[str, list[int]] = {}
        for r in refs:
            t = self._token_for(r, exchange)
            if t:
                tok_to_ids.setdefault(t, []).append(r.stock_id)
        if not tok_to_ids:
            return {}
        res = self._quote_tokens(exchange, list(tok_to_ids))
        out = {}
        for tok, q in res.items():
            for sid in tok_to_ids.get(tok, []):
                out[sid] = QuoteData(**{**q.to_dict(), "stock_id": sid})
        return out

    def get_market_snapshot(self, max_age: float = 0) -> list[QuoteData]:
        nse = self.tokens()["nse"]
        tok_to_sym = {t: s for s, t in nse.items()}
        res = self._quote_tokens("NSE", list(tok_to_sym))
        out = []
        for tok, q in res.items():
            q.symbol = tok_to_sym.get(tok, q.symbol)
            out.append(q)
        return out

    # ---- indices -------------------------------------------------------
    def get_indices(self, names: list[str]) -> list[IndexData]:
        idx = self.tokens()["index"]
        plan: dict[str, list[tuple[str, str]]] = {"NSE": [], "BSE": []}
        for name in names:
            seg = "BSE" if name.upper() == "SENSEX" else "NSE"
            for alias in INDEX_ALIASES.get(name.upper(), [norm_index_name(name)]):
                tok = idx.get((seg, alias))
                if tok:
                    plan[seg].append((name, tok))
                    break
        out = []
        for seg, items in plan.items():
            if not items:
                continue
            res = self._quote_tokens(seg, [t for _, t in items])
            for name, tok in items:
                q = res.get(tok)
                if q:
                    out.append(IndexData(name=name, ltp=q.ltp, source="angelone", data_status=LIVE,
                                         fetched_at=q.fetched_at, change=q.change, pchange=q.pchange,
                                         open=q.open, high=q.high, low=q.low, prev_close=q.prev_close,
                                         week52_high=q.week52_high, week52_low=q.week52_low,
                                         exchange_ts=q.exchange_ts))
        return out

    # ---- history -------------------------------------------------------
    def get_history(self, ref: StockRef, exchange: str, range_key: str) -> HistoryResult:
        interval, days, label = RANGE_PLAN.get(range_key, RANGE_PLAN["1Y"])
        tok = self._token_for(ref, exchange)
        if not tok:
            raise ProviderError("No Angel One instrument token for this stock/exchange")
        end = now_ist()
        start = end - timedelta(days=days)
        if range_key == "1D":
            start = end.replace(hour=9, minute=0, second=0, microsecond=0)
            if end.weekday() >= 5 or end.hour < 9:
                start = start - timedelta(days=4)  # show the last session(s)
        data = self._post("/rest/secure/angelbroking/historical/v1/getCandleData", {
            "exchange": exchange, "symboltoken": tok, "interval": interval,
            "fromdate": start.strftime("%Y-%m-%d %H:%M"), "todate": end.strftime("%Y-%m-%d %H:%M"),
        }, min_gap=0.4)
        candles = []
        for c in data.get("data") or []:
            ts = parse_exchange_time(c[0])
            if ts is None or num(c[4]) is None:
                continue
            candles.append(Candle(ts=ts, open=num(c[1]), high=num(c[2]), low=num(c[3]), close=num(c[4]),
                                  volume=num(c[5]) if len(c) > 5 else None))
        if range_key == "1D" and candles:
            last_day = candles[-1].ts.replace(tzinfo=None)
            last_ist = (last_day + timedelta(hours=5, minutes=30)).date()
            candles = [c for c in candles if (c.ts + timedelta(hours=5, minutes=30)).date() == last_ist]
        return HistoryResult(candles=candles, interval=label, source="angelone",
                             data_status="LIVE" if range_key in ("1D", "1W") else "HISTORICAL")

    def diagnostics(self, ref: Optional[StockRef] = None) -> dict:
        out = {"provider": self.name, "configured": self.is_configured(), "logged_in": bool(self._jwt),
               "last_error": self.last_error}
        if ref:
            try:
                out["token"] = self._token_for(ref, "NSE")
                out["quote"] = self.get_quote_detail(ref, "NSE").to_dict()
            except Exception as e:  # noqa: BLE001
                out["error"] = str(e)
        return out


_ = IST  # re-exported for type hints elsewhere
