"""
Chooses which provider to use.

  MARKET_DATA_PROVIDER (env) or Settings -> Data provider:
    auto       -> angelone if its credentials are in .env, else nse_public
    angelone   -> Angel One SmartAPI (official, free with account)
    nse_public -> NSE/BSE public website (free, unofficial)
    simulated  -> TEST MODE fake prices (clearly labelled)

If the primary provider fails, quotes fall back to the next provider in the
chain - and each quote keeps the label of the source it ACTUALLY came from.
Simulated is never used as a silent fallback for real data.
"""
from __future__ import annotations

import threading
from typing import Optional

from ...config import config
from .angelone import AngelOneProvider
from .base import MarketDataProvider
from .nse_public import NsePublicProvider
from .simulated import SimulatedProvider

_instances: dict[str, MarketDataProvider] = {}
_lock = threading.Lock()

PROVIDER_CLASSES = {
    "nse_public": NsePublicProvider,
    "angelone": AngelOneProvider,
    "simulated": SimulatedProvider,
}

PROVIDER_INFO = {
    "angelone": {
        "label": "Angel One SmartAPI", "cost": "Free (needs a free Angel One demat/trading account)",
        "realtime": "Live exchange prices", "official": True,
        "notes": "Recommended for 24/7 use: auto-login with TOTP, 50 symbols per request.",
    },
    "nse_public": {
        "label": "NSE/BSE public website", "cost": "Free, no account",
        "realtime": "Live prices as shown on nseindia.com, polled", "official": False,
        "notes": "Unofficial, can break or block without notice; NSE terms restrict automated access. Personal low-frequency use only.",
    },
    "simulated": {
        "label": "Simulated (test mode)", "cost": "Free", "realtime": "FAKE prices", "official": False,
        "notes": "For testing alerts & notifications only. Everything is labelled SIMULATED.",
    },
}


def get_provider_instance(name: str) -> MarketDataProvider:
    with _lock:
        if name not in _instances:
            cls = PROVIDER_CLASSES.get(name)
            if cls is None:
                raise ValueError(f"Unknown market data provider '{name}'")
            _instances[name] = cls()
        return _instances[name]


def resolve_provider_name(preferred: Optional[str] = None) -> str:
    name = (preferred or config.market_data_provider or "auto").lower()
    if name == "auto":
        return "angelone" if config.configured_integrations()["angelone"] else "nse_public"
    if name not in PROVIDER_CLASSES:
        return "nse_public"
    return name


def provider_chain(preferred: Optional[str] = None) -> list[MarketDataProvider]:
    primary = resolve_provider_name(preferred)
    if primary == "simulated":
        return [get_provider_instance("simulated")]
    chain = [primary]
    for fallback in ("angelone", "nse_public"):
        if fallback not in chain and (fallback != "angelone" or config.configured_integrations()["angelone"]):
            chain.append(fallback)
    return [get_provider_instance(n) for n in chain]
