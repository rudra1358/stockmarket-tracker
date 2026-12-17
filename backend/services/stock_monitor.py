"""
Continuous stock monitoring engine  -  the backbone of the app.

Runs on the SERVER (a background thread inside the web process, or a separate
process via `python -m backend.workers.monitor_worker`). It does not depend on
any browser being open.

One cycle:
  1. read market status (open / closed / holiday)
  2. load all ACTIVE alerts (+ watchlist stocks, to record intraday ticks)
  3. fetch the latest prices from the provider chain, grouped per exchange
  4. evaluate every alert  ->  fire atomically  ->  dispatch notifications
  5. re-arm recurring alerts, send reminders, follow up phone calls
  6. housekeeping: market snapshot, indices, end-of-day file, weekly company sync
  7. write a heartbeat (shown on the website + /api/health)

Poll interval: Settings -> poll_interval_sec while the market is open (default
15s), closed_market_interval_sec otherwise (default 300s). Creating/changing an
alert wakes the monitor immediately.

Single leader: a lease row in `worker_heartbeats` guarantees only ONE monitor
evaluates alerts even if you accidentally start two.
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from datetime import timedelta
from typing import Optional

from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from ..config import config
from ..database import session_scope
from ..models import (
    DEFAULT_USER_ID, Alert, AlertTrigger, AppEvent, Stock, UserSettings, WatchlistItem, WorkerHeartbeat,
    emit_event, get_state, set_state, utcnow,
)
from . import notification_service as notify
from .alert_engine import condition_met, should_rearm
from .market_data.market_hours import now_ist
from .quote_service import market_data
from .telegram_listener import TelegramListener
from .universe import load_seed, sync_universe, universe_needs_sync

log = logging.getLogger(__name__)

LEASE_NAME = "monitor"
LEASE_TIMEOUT = timedelta(seconds=60)


class StockMonitor:
    def __init__(self):
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.telegram = TelegramListener(self.stop_event)
        self.is_leader = False
        self._last: dict[str, float] = {}
        self._alerts_version = None
        self.last_cycle: dict = {}

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self.run_forever, name="stock-monitor", daemon=True)
        self.thread.start()
        log.info("Stock monitor started (owner %s)", self.owner)

    def stop(self) -> None:
        self.stop_event.set()
        self.wake_event.set()
        with session_scope() as db:  # release the lease so a restart takes over at once
            db.execute(update(WorkerHeartbeat).where(WorkerHeartbeat.name == LEASE_NAME,
                                                     WorkerHeartbeat.owner == self.owner)
                       .values(last_beat=utcnow() - LEASE_TIMEOUT * 2))

    def wake(self) -> None:
        self.wake_event.set()

    def run_forever(self) -> None:
        with session_scope() as db:
            notify.fail_interrupted(db)
        while not self.stop_event.is_set():
            if not self._acquire_lease():
                if self.is_leader:
                    log.warning("Lost monitor lease - another monitor is running")
                self.is_leader = False
                self.stop_event.wait(20)
                continue
            if not self.is_leader:
                self.is_leader = True
                log.info("This process is now the active monitor")
                self.telegram.start()
            started = time.monotonic()
            interval = 30
            try:
                interval = self.cycle()
                self._beat(int((time.monotonic() - started) * 1000), None)
            except Exception as e:  # noqa: BLE001 - the loop must never die
                log.exception("monitor cycle failed")
                self._beat(int((time.monotonic() - started) * 1000), f"{type(e).__name__}: {e}")
                interval = 20
            self._sleep(max(2.0, interval - (time.monotonic() - started)))

    def _sleep(self, seconds: float) -> None:
        """Sleep, but wake early when alerts change (this or another process)."""
        end = time.monotonic() + seconds
        self.wake_event.clear()
        while not self.stop_event.is_set() and time.monotonic() < end:
            if self.wake_event.wait(timeout=min(5.0, max(0.1, end - time.monotonic()))):
                return
            with session_scope() as db:
                v = get_state(db, "alerts_version")
            if v != self._alerts_version:
                return

    # ------------------------------------------------------------ lease / heartbeat
    def _acquire_lease(self) -> bool:
        now = utcnow()
        with session_scope() as db:
            res = db.execute(update(WorkerHeartbeat).where(
                WorkerHeartbeat.name == LEASE_NAME,
                (WorkerHeartbeat.owner == self.owner) | (WorkerHeartbeat.last_beat < now - LEASE_TIMEOUT),
            ).values(owner=self.owner, last_beat=now))
            if res.rowcount == 1:
                if not self.is_leader:
                    db.execute(update(WorkerHeartbeat).where(WorkerHeartbeat.name == LEASE_NAME)
                               .values(started_at=now, cycles=0))
                return True
            if db.get(WorkerHeartbeat, LEASE_NAME) is None:
                try:
                    db.execute(insert(WorkerHeartbeat).values(name=LEASE_NAME, owner=self.owner, started_at=now,
                                                              last_beat=now, cycles=0, info={}))
                    db.flush()
                    return True
                except IntegrityError:
                    db.rollback()
            return False

    def _beat(self, ms: int, error: Optional[str]) -> None:
        with session_scope() as db:
            hb = db.get(WorkerHeartbeat, LEASE_NAME)
            if hb and hb.owner == self.owner:
                hb.last_beat = utcnow()
                hb.cycles = (hb.cycles or 0) + 1
                hb.last_cycle_ms = ms
                hb.last_error = error
                hb.info = {**self.last_cycle, "telegram_listener_error": self.telegram.last_error,
                           "provider_errors": dict(market_data.last_errors)}

    def _due(self, key: str, every: float) -> bool:
        now = time.monotonic()
        if now - self._last.get(key, -1e9) >= every:
            self._last[key] = now
            return True
        return False

    # ------------------------------------------------------------ one cycle
    def cycle(self) -> float:
        with session_scope() as db:
            self._alerts_version = get_state(db, "alerts_version")
            settings = db.get(UserSettings, DEFAULT_USER_ID)
            poll = max(5, settings.poll_interval_sec if settings else 15)
            closed_poll = max(30, settings.closed_market_interval_sec if settings else 300)

            self._housekeeping(db)

            status = market_data.market_status(db)
            set_state(db, "last_market_status", status)
            is_open = bool(status.get("is_open"))

            alerts = db.scalars(select(Alert).where(Alert.status == "active")).all()
            n_eval = n_fired = n_missing = 0
            evaluate_now = is_open or self._due("closed_eval", closed_poll - 1) or self._new_alerts(alerts)
            if alerts and evaluate_now:
                n_eval, n_fired, n_missing = self._evaluate(db, alerts, is_open)
            elif is_open and self._due("watch_ticks", poll):
                self._record_watchlist(db)

            notify.process_reminders(db)
            if config.configured_integrations()["twilio_call"] and self._due("twilio_followup", 30):
                notify.follow_up_twilio_calls(db)

            self.last_cycle = {"at": utcnow().isoformat() + "Z", "market": status.get("status"),
                               "is_open": is_open, "active_alerts": len(alerts), "evaluated": n_eval,
                               "fired": n_fired, "price_unavailable": n_missing,
                               "provider": market_data.provider_name(db),
                               "next_check_in_sec": poll if is_open else closed_poll}
            emit_event(db, "monitor_cycle", self.last_cycle)
            return poll if is_open else min(closed_poll, 60)

    @staticmethod
    def _new_alerts(alerts: list[Alert]) -> bool:
        return any(a.last_checked_at is None for a in alerts)

    def _record_watchlist(self, db) -> None:
        stocks = db.scalars(select(Stock).join(WatchlistItem, WatchlistItem.stock_id == Stock.id)).all()
        nse = [s for s in stocks if s.nse_symbol]
        if nse:
            quotes = market_data.fetch_quotes(db, nse, "NSE")
            market_data.record_ticks(db, quotes.values())
            emit_event(db, "quotes", {"exchange": "NSE", "items": _compact(quotes)})

    def _evaluate(self, db, alerts: list[Alert], is_open: bool) -> tuple[int, int, int]:
        by_exchange: dict[str, dict[int, Stock]] = {"NSE": {}, "BSE": {}}
        for a in alerts:
            by_exchange[a.exchange][a.stock_id] = a.stock
        if is_open:   # also keep watchlist stocks fresh for the 1-day charts
            for s in db.scalars(select(Stock).join(WatchlistItem, WatchlistItem.stock_id == Stock.id)):
                if s.nse_symbol:
                    by_exchange["NSE"].setdefault(s.id, s)
        quotes: dict[tuple[str, int], object] = {}
        for exch, stocks in by_exchange.items():
            if not stocks:
                continue
            got = market_data.fetch_quotes(db, list(stocks.values()), exch)
            for sid, q in got.items():
                quotes[(exch, sid)] = q
            if is_open:
                market_data.record_ticks(db, got.values())
            if got:
                emit_event(db, "quotes", {"exchange": exch, "items": _compact(got)})
        db.commit()

        now = utcnow()
        n_eval = n_fired = n_missing = 0
        fired: list[int] = []
        for a in alerts:
            q = quotes.get((a.exchange, a.stock_id))
            if q is None or not q.ltp:
                n_missing += 1
                a.last_price_status = "UNAVAILABLE"
                a.last_checked_at = now
                continue
            # Safety: only act on prices fetched within the freshness window.
            if (now - q.fetched_at).total_seconds() > config.stale_after_sec:
                n_missing += 1
                a.last_price_status = "STALE"
                continue
            n_eval += 1
            prev = a.last_price
            a.last_price, a.last_price_status, a.last_checked_at = q.ltp, q.data_status, now
            if not a.armed:
                if a.frequency == "recurring" and should_rearm(a.condition, a.target_price, q.ltp, a.triggered_at,
                                                               a.cooldown_minutes, now):
                    a.armed = True
                    emit_event(db, "alert_rearmed", {"alert_id": a.id, "price": q.ltp})
                continue
            if not condition_met(a.condition, a.target_price, q.ltp, prev):
                continue
            trig_id = self._fire(db, a, q, now)
            if trig_id:
                fired.append(trig_id)
                n_fired += 1
        db.commit()
        for trig_id in fired:          # notifications go out after the DB commit
            notify.dispatch_trigger(trig_id)
        return n_eval, n_fired, n_missing

    def _fire(self, db, a: Alert, q, now) -> Optional[int]:
        """Atomically disarm + record a trigger. Returns trigger id, or None if
        another worker already fired it (duplicate protection)."""
        res = db.execute(update(Alert).where(Alert.id == a.id, Alert.status == "active", Alert.armed.is_(True))
                         .values(armed=False, trigger_count=Alert.trigger_count + 1, triggered_at=now,
                                 status="triggered" if a.frequency == "once" else "active",
                                 last_price=q.ltp, last_price_status=q.data_status, last_checked_at=now)
                         .execution_options(synchronize_session=False))
        if res.rowcount != 1:
            return None
        _, prefs = notify.user_snapshot(db, a.user_id)
        trig = AlertTrigger(alert_id=a.id, user_id=a.user_id, price=q.ltp, target_price=a.target_price,
                            condition=a.condition, data_source=q.source, data_status=q.data_status, triggered_at=now,
                            next_reminder_at=(now + timedelta(minutes=prefs["reminder_interval_min"])
                                              if prefs["max_reminders"] > 0 else None))
        db.add(trig)
        db.flush()
        log.warning("ALERT FIRED #%s %s %s %.2f (price %.2f, %s)", a.id, a.stock.nse_symbol or a.stock.bse_code,
                    a.condition, a.target_price, q.ltp, q.data_status)
        db.refresh(a)
        return trig.id

    # ------------------------------------------------------------ housekeeping
    def _housekeeping(self, db) -> None:
        if self._due("universe_check", 3600):
            if db.scalar(select(Stock.id).limit(1)) is None or universe_needs_sync(db):
                rep = sync_universe(db)
                if not rep.get("ok") and db.scalar(select(Stock.id).limit(1)) is None:
                    n = load_seed(db)
                    log.warning("Company list download failed; loaded %d seed companies for now. %s", n,
                                rep.get("sources"))
        status = get_state(db, "last_market_status") or {}
        if status.get("is_open") and self._due("snapshot", config.snapshot_interval_sec):
            try:
                market_data.refresh_snapshot(db)
            except Exception as e:  # noqa: BLE001
                log.warning("snapshot refresh failed: %s", e)
        if self._due("indices", 30 if status.get("is_open") else 600):
            try:
                market_data.get_indices(db, max_age=0)
            except Exception as e:  # noqa: BLE001
                log.warning("indices refresh failed: %s", e)
        # End-of-day prices for every NSE stock: once at startup, then daily after 19:00 IST
        ist = now_ist()
        if not market_data.is_simulated(db) and self._due("bhavcopy_check", 1800):
            last = (get_state(db, "bhavcopy") or {}).get("date")
            if last is None or (ist.weekday() < 5 and ist.hour >= 19 and last != ist.date().isoformat()):
                try:
                    market_data.load_bhavcopy(db)
                except Exception as e:  # noqa: BLE001
                    log.info("bhavcopy not loaded: %s", e)
        if self._due("prune", 3600):
            db.execute(delete(AppEvent).where(AppEvent.created_at < utcnow() - timedelta(hours=6)))
            market_data.prune_ticks(db)
            db.commit()


def _compact(quotes: dict) -> list[dict]:
    return [{"stock_id": sid, "ltp": q.ltp, "change": q.change, "pchange": q.pchange,
             "status": q.data_status, "source": q.source} for sid, q in quotes.items()]


def bump_alerts_version(db) -> None:
    """Call after creating/updating alerts so the monitor re-checks right away."""
    set_state(db, "alerts_version", uuid.uuid4().hex)


monitor = StockMonitor()
