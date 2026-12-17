"""
Alert rules - pure functions, no database or network (easy to unit test).

Conditions
  above     price >= target                       ("reaches or crosses above")
  below     price <= target                       ("reaches or crosses below")
  reaches   price within a tiny band of target, OR the price jumped THROUGH the
            target between two checks (we poll, so an exact print can be missed)
  pct_up    price >= base_price * (1 + percent/100)
  pct_down  price <= base_price * (1 - percent/100)

Duplicate protection ("don't call me 100 times")
  * frequency = once      -> after firing, the alert becomes `triggered` and stops.
  * frequency = recurring -> after firing the alert is DISARMED. It re-arms only
    when BOTH: the price has moved back across the target by REARM_BAND
    (hysteresis, e.g. 0.25%) AND the cool-down period has passed.
  * The database update that fires an alert is atomic
    (`UPDATE ... WHERE armed = true`), so two monitor processes can never fire
    the same alert twice.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

REARM_BAND = 0.0025          # 0.25 %
REACHES_TOLERANCE = 0.0005   # 0.05 % (min ₹0.05 = one tick)

CONDITION_LABELS = {
    "above": "Price crosses above",
    "below": "Price crosses below",
    "reaches": "Price reaches exactly",
    "pct_up": "Price rises by %",
    "pct_down": "Price falls by %",
}


def compute_target(condition: str, target_price: Optional[float], percent: Optional[float],
                   base_price: Optional[float]) -> float:
    """Threshold the monitor compares against."""
    if condition in ("pct_up", "pct_down"):
        if not percent or percent <= 0:
            raise ValueError("percent must be > 0 for percentage alerts")
        if not base_price or base_price <= 0:
            raise ValueError("a reference price is needed for percentage alerts")
        factor = 1 + percent / 100 if condition == "pct_up" else 1 - percent / 100
        if factor <= 0:
            raise ValueError("percent too large")
        return round(base_price * factor, 2)
    if target_price is None or target_price <= 0:
        raise ValueError("target price must be > 0")
    return round(float(target_price), 2)


def condition_met(condition: str, target: float, price: float, prev_price: Optional[float] = None) -> bool:
    if price is None or price <= 0:
        return False
    if condition in ("above", "pct_up"):
        return price >= target
    if condition in ("below", "pct_down"):
        return price <= target
    if condition == "reaches":
        tol = max(0.05, target * REACHES_TOLERANCE)
        if abs(price - target) <= tol:
            return True
        if prev_price is not None and prev_price > 0:
            return min(prev_price, price) <= target <= max(prev_price, price)
        return False
    raise ValueError(f"unknown condition {condition}")


def should_rearm(condition: str, target: float, price: float, last_triggered_at: Optional[datetime],
                 cooldown_minutes: int, now: datetime, band: float = REARM_BAND) -> bool:
    """For recurring alerts: may this alert fire again?"""
    if last_triggered_at and now - last_triggered_at < timedelta(minutes=max(0, cooldown_minutes)):
        return False
    if condition in ("above", "pct_up"):
        return price < target * (1 - band)
    if condition in ("below", "pct_down"):
        return price > target * (1 + band)
    if condition == "reaches":
        return abs(price - target) > target * band
    return False


def describe(condition: str, target: float, percent: Optional[float] = None,
             base_price: Optional[float] = None) -> str:
    t = f"₹{target:,.2f}"
    if condition == "above":
        return f"crosses above {t}"
    if condition == "below":
        return f"crosses below {t}"
    if condition == "reaches":
        return f"reaches {t}"
    if condition == "pct_up":
        return f"rises {percent:g}% from ₹{base_price:,.2f} (to {t})"
    if condition == "pct_down":
        return f"falls {percent:g}% from ₹{base_price:,.2f} (to {t})"
    return condition


def already_met_warning(condition: str, target: float, price: Optional[float]) -> Optional[str]:
    """Shown when creating an alert whose condition is true right now."""
    if price is None:
        return None
    if condition in ("above", "pct_up") and price >= target:
        return (f"The current price ₹{price:,.2f} is already at or above ₹{target:,.2f}. "
                "This alert will fire on the next check.")
    if condition in ("below", "pct_down") and price <= target:
        return (f"The current price ₹{price:,.2f} is already at or below ₹{target:,.2f}. "
                "This alert will fire on the next check.")
    return None
