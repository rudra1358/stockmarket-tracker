"""End-to-end: API -> monitor cycle -> trigger -> notifications, with simulated
prices and mocked notification providers (no real messages are sent)."""
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import app as app_module
from backend.database import init_db, session_scope
from backend.models import Alert, AlertTrigger, NotificationHistory, Stock, utcnow
from backend.services import channels
from backend.services.stock_monitor import StockMonitor
from backend.services.universe import load_seed


class FakeResp:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text
        self.headers = {"content-type": "application/json"}
        self.content = b"x"

    def json(self):
        return self._data


@pytest.fixture(scope="module")
def client():
    init_db()
    with session_scope() as db:
        if db.scalar(select(Stock.id).limit(1)) is None:
            load_seed(db)
    with TestClient(app_module.app) as c:
        yield c


@pytest.fixture
def tg_ok(monkeypatch):
    sent = []

    def fake_post(url, json=None, timeout=None, **kw):
        sent.append(json)
        return FakeResp(200, {"ok": True, "result": {"message_id": 42}})
    monkeypatch.setattr(httpx, "post", fake_post)
    return sent


def _stock_id(c, sym):
    return c.get(f"/api/stocks/search?q={sym}").json()["items"][0]["id"]


def _set_price(c, sid, price):
    r = c.post("/api/system/simulate-price", json={"stock_id": sid, "price": price})
    assert r.status_code == 200, r.text


def _cycle():
    m = StockMonitor()
    m._acquire_lease()
    m.is_leader = True
    m._last = {k: 1e18 for k in ("universe_check", "indices", "snapshot", "prune", "bhavcopy_check")}  # skip housekeeping
    return m.cycle()


def _wait_notifications(trigger_id, n=3):
    import time
    for _ in range(50):
        with session_scope() as db:
            rows = db.scalars(select(NotificationHistory).where(NotificationHistory.trigger_id == trigger_id)).all()
            if len(rows) >= n and all(r.delivery_status != "pending" for r in rows):
                return {r.notification_type: (r.delivery_status, r.error) for r in rows}
        time.sleep(0.1)
    raise AssertionError("notifications did not finish")


def test_full_alert_flow(client, tg_ok):
    client.put("/api/settings", json={"telegram_chat_id": "123456789"})
    sid = _stock_id(client, "RELIANCE")
    _set_price(client, sid, 1450)
    r = client.post("/api/alerts", json={"stock_id": sid, "condition": "above", "target_price": 1500,
                                         "channels": ["sound", "browser", "telegram"]})
    assert r.status_code == 201, r.text
    alert_id = r.json()["alert"]["id"]
    assert r.json()["warning"] is None           # 1450 < 1500

    _cycle()                                     # price 1450: nothing fires
    assert client.get(f"/api/alerts/{alert_id}").json()["alert"]["status"] == "active"

    _set_price(client, sid, 1502)
    _cycle()                                     # price 1502: fires
    a = client.get(f"/api/alerts/{alert_id}").json()
    assert a["alert"]["status"] == "triggered" and a["alert"]["trigger_count"] == 1
    trig = a["triggers"][0]
    assert trig["price"] == 1502 and trig["data_status"] == "SIMULATED"

    result = _wait_notifications(trig["id"])
    assert result["telegram"][0] == "delivered"
    assert result["browser"][0] == "sent" and result["sound"][0] == "sent"
    assert "[TEST - SIMULATED PRICE]" in tg_ok[-1]["text"] and "1,502.00" in tg_ok[-1]["text"]
    assert tg_ok[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == f"ack:{trig['id']}"

    _cycle()                                     # still above: must NOT fire again
    assert client.get(f"/api/alerts/{alert_id}").json()["alert"]["trigger_count"] == 1

    assert client.post(f"/api/alerts/triggers/{trig['id']}/acknowledge").json()["acknowledged"] == 1


def test_recurring_rearm_and_no_spam(client, tg_ok):
    sid = _stock_id(client, "TCS")
    _set_price(client, sid, 3200)
    r = client.post("/api/alerts", json={"stock_id": sid, "condition": "below", "target_price": 3100,
                                         "channels": ["telegram"], "frequency": "recurring", "cooldown_minutes": 0})
    alert_id = r.json()["alert"]["id"]
    _set_price(client, sid, 3090)
    for _ in range(4):                           # stays below for 4 checks -> ONE trigger
        _cycle()
    assert client.get(f"/api/alerts/{alert_id}").json()["alert"]["trigger_count"] == 1
    _set_price(client, sid, 3150)                # back above target by > 0.25% -> re-arms
    _cycle()
    assert client.get(f"/api/alerts/{alert_id}").json()["alert"]["armed"] is True
    _set_price(client, sid, 3080)
    _cycle()
    assert client.get(f"/api/alerts/{alert_id}").json()["alert"]["trigger_count"] == 2


def test_duplicate_fire_is_impossible(client):
    """Two monitors racing on the same alert: only one trigger row."""
    sid = _stock_id(client, "INFY")
    _set_price(client, sid, 1500)
    alert_id = client.post("/api/alerts", json={"stock_id": sid, "condition": "above", "target_price": 1400,
                                                "channels": ["sound"]}).json()["alert"]["id"]
    from datetime import datetime
    from types import SimpleNamespace
    q = SimpleNamespace(ltp=1500.0, source="simulated", data_status="SIMULATED")
    with session_scope() as db:
        a = db.get(Alert, alert_id)
        m = StockMonitor()
        first = m._fire(db, a, q, utcnow())
        second = m._fire(db, a, q, utcnow())
    assert first is not None and second is None
    with session_scope() as db:
        assert len(db.scalars(select(AlertTrigger).where(AlertTrigger.alert_id == alert_id)).all()) == 1


def test_provider_failure_is_recorded_as_failed(client, monkeypatch):
    """Never report success the provider didn't confirm."""
    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResp(400, {"ok": False, "error_code": 400,
                                                                       "description": "Bad Request: chat not found"}))
    res = client.post("/api/settings/test/telegram").json()
    assert res["status"] == "failed" and "chat not found" in res["error"]


def test_callmebot_error_page_is_failure(client, monkeypatch):
    client.put("/api/settings", json={"callmebot_username": "@my_name"})
    monkeypatch.setattr(httpx, "get", lambda *a, **k: FakeResp(200, None, "<p>Error: user @my_name not authorized</p>"))
    res = client.post("/api/settings/test/callmebot_call").json()
    assert res["status"] == "failed"


CALLMEBOT_BUSY_PAGE = ('<html><head><script>window.dataLayer = window.dataLayer || []; function gtag()'
                       '{dataLayer.push(arguments);} gtag("js", new Date()); gtag("config", "UA-149177385-1");'
                       '</script></head><body><p>ERROR: Two calls to the same user (@my_name) within 65 seconds.'
                       '</p></body></html>')


def test_callmebot_busy_error_is_readable(client, monkeypatch):
    """The real message must survive, not the page's analytics script."""
    client.put("/api/settings", json={"callmebot_username": "@my_name"})
    monkeypatch.setattr(httpx, "get", lambda *a, **k: FakeResp(200, None, CALLMEBOT_BUSY_PAGE))
    res = client.post("/api/settings/test/callmebot_call").json()
    assert res["status"] == "failed"
    assert res["error"].startswith("CallMeBot HTTP 200: ERROR: Two calls to the same user")
    assert "gtag" not in res["error"] and "wait a minute" in res["error"]


def test_callmebot_alert_call_waits_while_busy(monkeypatch):
    """A real alert refused as 'too soon' is placed again after a pause; a test is not."""
    answers = [FakeResp(200, None, CALLMEBOT_BUSY_PAGE), FakeResp(200, None, "<p>Call queued</p>")]
    monkeypatch.setattr(httpx, "get", lambda *a, **k: answers.pop(0))
    pauses = []
    monkeypatch.setattr(channels.time, "sleep", pauses.append)
    ctx = channels.NotificationContext(kind="alert", title="t", text="t", html_text="t", voice="Attention!",
                                       user={"callmebot_username": "@my_name"})
    res = channels.send_callmebot_call(ctx)
    assert res.status == "sent" and pauses == [channels.CALLMEBOT_BUSY_WAIT_SEC] and not answers


def test_unconfigured_channel_is_skipped(client):
    res = client.post("/api/settings/test/twilio_call").json()
    assert res["status"] == "skipped" and "TWILIO" in res["error"]


def test_validation(client):
    sid = _stock_id(client, "SBIN")
    r = client.post("/api/alerts", json={"stock_id": sid, "condition": "above", "channels": ["telegram"]})
    assert r.status_code == 422 and "target_price" in r.json()["detail"]
    r = client.post("/api/alerts", json={"stock_id": sid, "condition": "above", "target_price": 10,
                                         "channels": ["pigeon"]})
    assert r.status_code == 422
    assert client.put("/api/settings", json={"phone_number": "12345"}).status_code == 422
    assert client.put("/api/settings", json={"phone_number": "9876543210"}).json()["phone_number"] == "+919876543210"


def test_pause_resume_edit_delete(client):
    sid = _stock_id(client, "ITC")
    aid = client.post("/api/alerts", json={"stock_id": sid, "condition": "pct_up", "percent": 5, "base_price": 400,
                                           "channels": ["sound"]}).json()["alert"]["id"]
    assert client.get(f"/api/alerts/{aid}").json()["alert"]["target_price"] == 420
    assert client.post(f"/api/alerts/{aid}/pause").json()["alert"]["status"] == "paused"
    assert client.post(f"/api/alerts/{aid}/resume").json()["alert"]["status"] == "active"
    assert client.put(f"/api/alerts/{aid}", json={"condition": "below", "target_price": 380}).json()["alert"]["target_price"] == 380
    assert client.delete(f"/api/alerts/{aid}").status_code == 200
    assert client.get(f"/api/alerts/{aid}").status_code == 404


def test_secrets_never_exposed(client):
    body = client.get("/api/settings").text
    assert "TEST_TOKEN" not in body
    assert client.get("/api/settings").json()["integrations"]["telegram"] is True


def test_public_host_without_password_is_locked(client, monkeypatch):
    """On a public host (e.g. a Hugging Face Space) nothing works until APP_PASSWORD is set."""
    from backend import config as cfg_mod
    import dataclasses
    locked = dataclasses.replace(cfg_mod.config, require_password=True, app_password="")
    monkeypatch.setattr("backend.security.config", locked)
    st = client.get("/api/auth/status").json()
    assert st["setup_required"] is True
    assert client.get("/api/alerts").status_code == 503
    assert client.post("/api/settings/test/telegram").status_code == 503
    assert client.get("/api/health").status_code in (200, 503)   # health stays public
