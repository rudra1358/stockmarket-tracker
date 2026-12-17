"""
Provider-neutral data types + the interface every market-data provider implements.

To add a new provider (Upstox, Dhan, Kite ...):
  1. create `services/market_data/<name>.py` with a class subclassing MarketDataProvider
  2. register it in `registry.py`
Nothing else in the app needs to change: alerts, API and UI only see these types.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional


# Data quality labels shown everywhere in the UI.
LIVE = "LIVE"            # real-time exchange price fetched just now
DELAYED = "DELAYED"      # known-delayed source
EOD = "EOD"              # end-of-day / historical close (bhavcopy)
SIMULATED = "SIMULATED"  # TEST MODE ONLY - fake prices, never real


class ProviderError(Exception):
    """Provider failed (network, HTTP error, unexpected payload)."""


class ProviderUnavailable(ProviderError):
    """Provider is temporarily switched off (circuit breaker / not configured)."""


class NotSupported(ProviderError):
    """This provider cannot do that operation."""


@dataclass
class StockRef:
    """What a provider needs to identify a stock."""
    stock_id: int
    company_name: str = ""
    nse_symbol: Optional[str] = None
    bse_code: Optional[str] = None
    isin: Optional[str] = None
    angel_token_nse: Optional[str] = None
    angel_token_bse: Optional[str] = None

    @classmethod
    def from_model(cls, s) -> "StockRef":
        return cls(stock_id=s.id, company_name=s.company_name, nse_symbol=s.nse_symbol,
                   bse_code=s.bse_code, isin=s.isin, angel_token_nse=s.angel_token_nse,
                   angel_token_bse=s.angel_token_bse)


@dataclass
class QuoteData:
    exchange: str
    ltp: float
    source: str
    data_status: str
    fetched_at: datetime
    exchange_ts: Optional[datetime] = None
    stock_id: Optional[int] = None
    symbol: Optional[str] = None          # NSE symbol or BSE code - used by bulk snapshots
    isin: Optional[str] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    prev_close: Optional[float] = None
    change: Optional[float] = None
    pchange: Optional[float] = None
    volume: Optional[float] = None
    traded_value_cr: Optional[float] = None
    week52_high: Optional[float] = None
    week52_low: Optional[float] = None
    market_cap_cr: Optional[float] = None
    shares_outstanding: Optional[float] = None
    company_name: Optional[str] = None
    sector: Optional[str] = None
    industry: Optional[str] = None

    def fill_derived(self) -> "QuoteData":
        """Compute change / %change from prev_close when the source didn't send them."""
        if self.prev_close and self.ltp:
            if self.change is None:
                self.change = round(self.ltp - self.prev_close, 2)
            if self.pchange is None:
                self.pchange = round((self.ltp - self.prev_close) / self.prev_close * 100, 2)
        if self.market_cap_cr is None and self.shares_outstanding and self.ltp:
            self.market_cap_cr = round(self.shares_outstanding * self.ltp / 1e7, 2)
        return self

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class IndexData:
    name: str
    ltp: float
    source: str
    data_status: str
    fetched_at: datetime
    change: Optional[float] = None
    pchange: Optional[float] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    prev_close: Optional[float] = None
    week52_high: Optional[float] = None
    week52_low: Optional[float] = None
    exchange_ts: Optional[datetime] = None


@dataclass
class Candle:
    ts: datetime          # UTC
    open: Optional[float]
    high: Optional[float]
    low: Optional[float]
    close: float
    volume: Optional[float] = None


@dataclass
class HistoryResult:
    candles: list[Candle]
    interval: str         # "1m", "5m", "15m", "1d", "tick"
    source: str
    data_status: str      # LIVE (intraday incl. today) | HISTORICAL | SIMULATED
    note: str = ""


@dataclass
class MarketStatus:
    is_open: bool
    status: str           # Open | Closed | Pre-open
    message: str
    source: str
    trade_date: Optional[str] = None
    extra: dict = field(default_factory=dict)


class MarketDataProvider:
    name: str = "base"
    label: str = "Base provider"
    nominal_status: str = LIVE
    supports_bulk_snapshot: bool = False

    def is_configured(self) -> bool:
        return True

    # --- required -------------------------------------------------------
    def get_quotes(self, refs: list[StockRef], exchange: str) -> dict[int, QuoteData]:
        """Latest quote for several stocks on one exchange. Returns {stock_id: QuoteData}.
        Stocks that could not be fetched are simply missing from the dict."""
        raise NotImplementedError

    def get_indices(self, names: list[str]) -> list[IndexData]:
        raise NotImplementedError

    # --- optional -------------------------------------------------------
    def get_quote_detail(self, ref: StockRef, exchange: str) -> QuoteData:
        quotes = self.get_quotes([ref], exchange)
        if ref.stock_id not in quotes:
            raise ProviderError(f"No quote returned for {ref.nse_symbol or ref.bse_code}")
        return quotes[ref.stock_id]

    def get_market_snapshot(self) -> list[QuoteData]:
        """Quotes for (nearly) the whole market in as few requests as possible."""
        raise NotSupported(f"{self.name} has no bulk snapshot")

    def get_history(self, ref: StockRef, exchange: str, range_key: str) -> HistoryResult:
        raise NotSupported(f"{self.name} has no historical data")

    def get_market_status(self) -> MarketStatus:
        raise NotSupported(f"{self.name} has no market status")

    def diagnostics(self, ref: Optional[StockRef] = None) -> dict:
        return {"provider": self.name}
