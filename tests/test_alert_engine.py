from datetime import datetime, timedelta

import pytest

from backend.services.alert_engine import (
    already_met_warning, compute_target, condition_met, describe, should_rearm,
)


def test_above_and_below():
    assert condition_met("above", 1500, 1500)          # reaching counts
    assert condition_met("above", 1500, 1502.5)
    assert not condition_met("above", 1500, 1499.95)
    assert condition_met("below", 3100, 3100)
    assert condition_met("below", 3100, 3050)
    assert not condition_met("below", 3100, 3100.05)


def test_reaches_band_and_jump_through():
    assert condition_met("reaches", 1500, 1500.4)       # within 0.05% (0.75)
    assert not condition_met("reaches", 1500, 1501.0)
    # price jumped from 1495 to 1506 between two polls -> it passed 1500
    assert condition_met("reaches", 1500, 1506, prev_price=1495)
    assert condition_met("reaches", 1500, 1494, prev_price=1503)
    assert not condition_met("reaches", 1500, 1510, prev_price=1505)


def test_percentage_targets():
    assert compute_target("pct_up", None, 5, 1000) == 1050
    assert compute_target("pct_down", None, 10, 1000) == 900
    assert condition_met("pct_up", 1050, 1050.1)
    assert condition_met("pct_down", 900, 899)
    with pytest.raises(ValueError):
        compute_target("pct_up", None, None, 1000)
    with pytest.raises(ValueError):
        compute_target("above", 0, None, None)


def test_rearm_needs_hysteresis_and_cooldown():
    now = datetime(2026, 12, 17, 10, 0)
    fired = now - timedelta(minutes=5)
    # still above target -> never re-arm (this is what prevents 100 calls)
    assert not should_rearm("above", 1500, 1510, fired, 0, now)
    # a tiny dip below (inside the 0.25% band) is not enough
    assert not should_rearm("above", 1500, 1498, fired, 0, now)
    # a real move back below, but cooldown (30 min) not over
    assert not should_rearm("above", 1500, 1490, fired, 30, now)
    # real move back + cooldown over
    assert should_rearm("above", 1500, 1490, now - timedelta(minutes=31), 30, now)
    assert should_rearm("below", 3100, 3120, None, 0, now)


def test_describe_and_warning():
    assert describe("above", 1500) == "crosses above ₹1,500.00"
    assert "already at or above" in already_met_warning("above", 1500, 1510)
    assert already_met_warning("above", 1500, 1450) is None
