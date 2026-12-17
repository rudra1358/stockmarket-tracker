"""
Indian market session clock (NSE/BSE equity, cash segment).

  Pre-open  : 09:00 - 09:15 IST
  Normal    : 09:15 - 15:30 IST
  Weekends and exchange holidays are closed.

Holidays are fetched from NSE's holiday calendar when available (see
nse_public.fetch_trading_holidays) and cached in the `system_state` table.
If that isn't reachable we fall back to the weekday schedule only and say so.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
PRE_OPEN = time(9, 0)
OPEN = time(9, 15)
CLOSE = time(15, 30)


def now_ist() -> datetime:
    return datetime.now(IST)


def to_utc_naive(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=IST)          # exchange timestamps are IST
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def parse_exchange_time(value) -> datetime | None:
    """Parse the many timestamp formats NSE/BSE/brokers use. Returns naive UTC."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        # epoch seconds or ms
        v = float(value)
        if v > 1e12:
            v /= 1000.0
        try:
            return datetime.fromtimestamp(v, tz=timezone.utc).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
    s = str(value).strip()
    if not s or s in {"-", "NA"}:
        return None
    fmts = (
        "%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y",
        "%d %b %Y %H:%M:%S", "%d %b %Y %H:%M", "%d %b %Y | %H:%M", "%d %b %y | %H:%M", "%d %b %y | %H:%M:%S",
        "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
        "%d %b %Y", "%b %d %Y %I:%M%p",
    )
    s_clean = s.replace("IST", "").replace("  ", " ").strip()
    try:
        return to_utc_naive(datetime.fromisoformat(s_clean))
    except ValueError:
        pass
    for fmt in fmts:
        try:
            return to_utc_naive(datetime.strptime(s_clean, fmt))
        except ValueError:
            continue
    return None


def session_state(at: datetime | None = None, holidays: set[date] | None = None) -> dict:
    """Return {'is_open', 'status', 'message', 'next_open_ist'} for the schedule."""
    at = (at or now_ist()).astimezone(IST)
    holidays = holidays or set()
    d, t = at.date(), at.time()

    def _next_open(from_dt: datetime) -> datetime:
        day = from_dt.date()
        if from_dt.time() >= OPEN:
            day += timedelta(days=1)
        while day.weekday() >= 5 or day in holidays:
            day += timedelta(days=1)
        return datetime.combine(day, OPEN, tzinfo=IST)

    if d.weekday() >= 5:
        return {"is_open": False, "status": "Closed", "message": "Weekend - market closed",
                "next_open_ist": _next_open(at).isoformat()}
    if d in holidays:
        return {"is_open": False, "status": "Closed", "message": "Exchange holiday",
                "next_open_ist": _next_open(at).isoformat()}
    if PRE_OPEN <= t < OPEN:
        return {"is_open": False, "status": "Pre-open", "message": "Pre-open session (09:00-09:15)",
                "next_open_ist": datetime.combine(d, OPEN, tzinfo=IST).isoformat()}
    if OPEN <= t < CLOSE:
        return {"is_open": True, "status": "Open", "message": "Normal market (09:15-15:30)",
                "next_open_ist": None}
    return {"is_open": False, "status": "Closed", "message": "Market closed for the day" if t >= CLOSE else "Market opens at 09:15",
            "next_open_ist": _next_open(at).isoformat()}
