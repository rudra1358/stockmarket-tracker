"""
TEST MODE provider - generates FAKE prices so you can test alerts and
notifications at night, on weekends, or before you have configured a real
data source.

Every value it returns is labelled SIMULATED, the UI shows a red "SIMULATED
DATA" banner, and every notification sent from it starts with "[TEST - SIMULATED
PRICE]". It never pretends to be live market data.

You can also force a price (Settings -> Test mode, or
POST /api/system/simulate-price) to trigger an alert deterministically.
"""
from __future__ import annotations

import hashlib
import math
import random
import threading
from datetime import timedelta
from typing import Optional

from .base import (
    SIMULATED, Candle, HistoryResult, IndexData, MarketDataProvider, MarketStatus, QuoteData, StockRef,
)
from .market_hours import now_ist, to_utc_naive

INDEX_BASE = {"NIFTY 50": 24000.0, "NIFTY NEXT 50": 66000.0, "NIFTY BANK": 52000.0, "SENSEX": 79000.0,
              "NIFTY IT": 38000.0, "NIFTY MIDCAP 100": 55000.0, "NIFTY SMALLCAP 100": 17500.0}


def _seed(key: str) -> int:
    return int(hashlib.sha256(key.encode()).hexdigest()[:12], 16)


class SimulatedProvider(MarketDataProvider):
    name = "simulated"
    label = "Simulated prices (TEST MODE - not real)"
    nominal_status = SIMULATED
    supports_bulk_snapshot = False

    def __init__(self):
        self._lock = threading.Lock()
        self._prices: dict[str, float] = {}
        self._prev: dict[str, float] = {}
        self._overrides: dict[str, float] = {}

    def _key(self, ref: StockRef, exchange: str) -> str:
        return f"{exchange}:{ref.nse_symbol or ref.bse_code or ref.stock_id}"

    def _base(self, key: str) -> float:
        rnd = random.Random(_seed(key))
        return round(math.exp(rnd.uniform(math.log(40), math.log(4000))), 2)

    def set_price(self, ref: StockRef, exchange: str, price: float) -> None:
        with self._lock:
            k = self._key(ref, exchange)
            self._overrides[k] = float(price)
            self._prices[k] = float(price)

    def clear_override(self, ref: StockRef, exchange: str) -> None:
        with self._lock:
            self._overrides.pop(self._key(ref, exchange), None)

    def _tick(self, key: str) -> float:
        with self._lock:
            if key in self._overrides:
                return self._overrides[key]
            p = self._prices.get(key)
            if p is None:
                p = self._base(key)
                self._prev[key] = round(p * random.uniform(0.97, 1.03), 2)
            p = max(1.0, p * (1 + random.gauss(0, 0.0015)))
            self._prices[key] = round(p, 2)
            return self._prices[key]

    def get_quotes(self, refs: list[StockRef], exchange: str) -> dict[int, QuoteData]:
        out = {}
        now = to_utc_naive(now_ist())
        for r in refs:
            k = self._key(r, exchange)
            p = self._tick(k)
            prev = self._prev.get(k) or round(p * 0.99, 2)
            base = self._base(k)
            out[r.stock_id] = QuoteData(
                exchange=exchange, ltp=p, source="simulated", data_status=SIMULATED, fetched_at=now,
                exchange_ts=now, stock_id=r.stock_id, symbol=r.nse_symbol or r.bse_code, open=prev,
                high=max(p, prev) * 1.004, low=min(p, prev) * 0.996, prev_close=prev,
                volume=float(_seed(k) % 5_000_000 + 10_000), week52_high=round(base * 1.35, 2),
                week52_low=round(base * 0.7, 2),
            ).fill_derived()
        return out

    def get_indices(self, names: list[str]) -> list[IndexData]:
        now = to_utc_naive(now_ist())
        out = []
        for n in names:
            key = f"IDX:{n}"
            with self._lock:
                p = self._prices.get(key) or INDEX_BASE.get(n.upper(), 10000.0)
                p = round(p * (1 + random.gauss(0, 0.0004)), 2)
                self._prices[key] = p
            prev = INDEX_BASE.get(n.upper(), 10000.0)
            out.append(IndexData(name=n, ltp=p, source="simulated", data_status=SIMULATED, fetched_at=now,
                                 change=round(p - prev, 2), pchange=round((p - prev) / prev * 100, 2),
                                 open=prev, high=max(p, prev), low=min(p, prev), prev_close=prev, exchange_ts=now))
        return out

    def get_market_status(self) -> MarketStatus:
        return MarketStatus(is_open=True, status="Open", message="SIMULATED market - always open in test mode",
                            source="simulated")

    def get_history(self, ref: StockRef, exchange: str, range_key: str) -> HistoryResult:
        k = self._key(ref, exchange)
        last = self._prices.get(k) or self._base(k)
        points = {"1D": (75, timedelta(minutes=5)), "1W": (35, timedelta(hours=4)), "1M": (22, timedelta(days=1)),
                  "3M": (63, timedelta(days=1)), "6M": (126, timedelta(days=1)), "1Y": (250, timedelta(days=1)),
                  "5Y": (260, timedelta(days=7))}.get(range_key, (250, timedelta(days=1)))
        n, step = points
        rnd = random.Random(_seed(k + range_key))
        prices = [last]
        for _ in range(n - 1):
            prices.append(max(1.0, prices[-1] / (1 + rnd.gauss(0.0003, 0.012))))
        prices.reverse()
        end = to_utc_naive(now_ist())
        candles = [Candle(ts=end - step * (n - 1 - i), open=p, high=p * 1.005, low=p * 0.995, close=round(p, 2))
                   for i, p in enumerate(prices)]
        return HistoryResult(candles=candles, interval="sim", source="simulated", data_status=SIMULATED,
                             note="Simulated history - NOT real prices")

    def diagnostics(self, ref: Optional[StockRef] = None) -> dict:
        return {"provider": self.name, "overrides": dict(self._overrides)}
