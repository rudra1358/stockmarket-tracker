"""
A polite HTTP client for exchange websites (nseindia.com / bseindia.com).

Why curl_cffi instead of `requests`?
  NSE (and BSE) sit behind Akamai bot protection, which rejects clients by their
  TLS fingerprint. curl_cffi sends the same TLS handshake as a real Chrome
  browser, so the request is accepted. (Confirmed by the maintained nsepython /
  bse-index-data libraries, which switched to curl_cffi for the same reason.)

Politeness + resilience built in:
  * global throttle   - at most one request every `min_interval` seconds
  * cookie warm-up    - visits the homepage first, re-warms on 401/403
  * circuit breaker   - after repeated failures we stop calling the site for a
                        while (30s, 60s ... up to 10 min) instead of hammering it
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from .base import ProviderError, ProviderUnavailable

log = logging.getLogger(__name__)

BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
}


class PoliteClient:
    def __init__(self, name: str, warmup_urls: list[str], min_interval: float = 0.6,
                 default_headers: Optional[dict] = None, warmup_ttl: float = 600.0):
        self.name = name
        self.warmup_urls = warmup_urls
        self.min_interval = max(0.1, min_interval)
        self.default_headers = {**BROWSER_HEADERS, **(default_headers or {})}
        self.warmup_ttl = warmup_ttl
        self._lock = threading.Lock()          # serialises requests -> throttle is exact
        self._session = None
        self._warmed_at = 0.0
        self._last_request = 0.0
        self._fail_streak = 0
        self._circuit_open_until = 0.0
        self.last_error: Optional[str] = None
        self.last_success_at: Optional[float] = None
        self.request_count = 0

    # ------------------------------------------------------------------ internals
    def _new_session(self):
        try:
            from curl_cffi import requests as creq
        except ImportError as e:  # pragma: no cover
            raise ProviderUnavailable("curl_cffi is not installed: pip install curl_cffi") from e
        s = creq.Session(impersonate="chrome")
        s.headers.update(self.default_headers)
        return s

    def _throttle(self):
        wait = self.min_interval - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def _warm(self, force: bool = False):
        if self._session is None or force:
            self._session = self._new_session()
            self._warmed_at = 0.0
        if not force and time.monotonic() - self._warmed_at < self.warmup_ttl:
            return
        for url in self.warmup_urls:
            try:
                self._throttle()
                self._session.get(url, timeout=20,
                                  headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
                self.request_count += 1
            except Exception as e:  # noqa: BLE001 - warm-up is best effort
                log.warning("%s warm-up %s failed: %s", self.name, url, e)
        self._warmed_at = time.monotonic()

    def _record_failure(self, msg: str):
        self._fail_streak += 1
        self.last_error = msg
        if self._fail_streak >= 4:
            backoff = min(600, 30 * 2 ** (self._fail_streak - 4))
            self._circuit_open_until = time.monotonic() + backoff
            log.error("%s: %d consecutive failures - pausing requests for %ss (%s)",
                      self.name, self._fail_streak, backoff, msg)

    def circuit_state(self) -> dict:
        remaining = max(0.0, self._circuit_open_until - time.monotonic())
        return {"open": remaining > 0, "retry_in_sec": round(remaining), "fail_streak": self._fail_streak,
                "last_error": self.last_error, "requests": self.request_count}

    # ------------------------------------------------------------------ public
    def get(self, url: str, *, params: Optional[dict] = None, referer: Optional[str] = None,
            accept: str = "application/json, text/plain, */*", timeout: float = 20,
            warm: bool = True):
        with self._lock:
            if time.monotonic() < self._circuit_open_until:
                raise ProviderUnavailable(
                    f"{self.name} paused after repeated errors; retry in "
                    f"{round(self._circuit_open_until - time.monotonic())}s ({self.last_error})")
            headers = {"Accept": accept}
            if referer:
                headers["Referer"] = referer
            for attempt in (1, 2):
                try:
                    if warm:
                        self._warm(force=attempt == 2)
                    elif self._session is None:
                        self._session = self._new_session()
                    self._throttle()
                    resp = self._session.get(url, params=params, headers=headers, timeout=timeout)
                    self.request_count += 1
                except Exception as e:  # network error
                    if attempt == 2:
                        self._record_failure(f"network: {e}")
                        raise ProviderError(f"{self.name}: network error for {url}: {e}") from e
                    continue
                if resp.status_code in (401, 403, 429, 503) and attempt == 1:
                    log.info("%s: HTTP %s on %s - re-warming cookies and retrying", self.name, resp.status_code, url)
                    if resp.status_code == 429:
                        time.sleep(3)
                    continue
                if resp.status_code != 200:
                    self._record_failure(f"HTTP {resp.status_code} for {url}")
                    raise ProviderError(f"{self.name}: HTTP {resp.status_code} for {url}")
                self._fail_streak = 0
                self.last_success_at = time.time()
                return resp
            raise ProviderError(f"{self.name}: request failed for {url}")  # pragma: no cover

    def get_json(self, url: str, **kw):
        resp = self.get(url, **kw)
        try:
            return resp.json()
        except ValueError as e:
            body = (resp.text or "")[:160].replace("\n", " ")
            self._record_failure(f"non-JSON body from {url}")
            raise ProviderError(f"{self.name}: expected JSON from {url}, got: {body!r}") from e

    def get_text(self, url: str, **kw) -> str:
        kw.setdefault("accept", "text/csv,text/plain,*/*")
        return self.get(url, **kw).text
