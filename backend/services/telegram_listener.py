"""
Two-way Telegram bot (free). Long-polls Telegram's getUpdates.

Commands you can send to your bot:
  /start or /id  -> replies with your chat ID (paste it into Settings)
  /ack           -> acknowledge all open alerts (stops reminders & sounds)
  /alerts        -> list your active alerts with last price
  /status        -> monitor + market status
Tapping the "✅ Acknowledge" button under an alert message also acknowledges it.

Only the chat ID saved in Settings may use /ack, /alerts and /status.
"""
from __future__ import annotations

import logging
import threading

import httpx
from sqlalchemy import select

from ..config import config
from ..database import session_scope
from ..models import DEFAULT_USER_ID, Alert, UserSettings, WorkerHeartbeat, get_state, set_state, utcnow
from .channels import telegram_api
from .notification_service import acknowledge

log = logging.getLogger(__name__)


class TelegramListener:
    def __init__(self, stop_event: threading.Event):
        self.stop_event = stop_event
        self.thread: threading.Thread | None = None
        self.last_error: str | None = None

    def start(self):
        if not config.telegram_bot_token:
            log.info("Telegram listener not started (TELEGRAM_BOT_TOKEN not set)")
            return
        self.thread = threading.Thread(target=self._run, name="telegram-listener", daemon=True)
        self.thread.start()

    def _run(self):
        with session_scope() as db:
            offset = get_state(db, "telegram_offset", 0) or 0
        while not self.stop_event.is_set():
            try:
                data = telegram_api("getUpdates", {"offset": offset, "timeout": 25,
                                                   "allowed_updates": ["message", "callback_query"]}, timeout=35)
                if not data.get("ok"):
                    self.last_error = data.get("description")
                    if data.get("error_code") == 409:
                        log.warning("Telegram: another getUpdates/webhook is active for this bot: %s", self.last_error)
                    self.stop_event.wait(15)
                    continue
                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    try:
                        self._handle(upd)
                    except Exception:  # noqa: BLE001
                        log.exception("telegram update handling failed")
                if data.get("result"):
                    with session_scope() as db:
                        set_state(db, "telegram_offset", offset)
                self.last_error = None
            except httpx.HTTPError as e:
                self.last_error = str(e)
                self.stop_event.wait(10)

    @staticmethod
    def _allowed_chat() -> str | None:
        with session_scope() as db:
            s = db.get(UserSettings, DEFAULT_USER_ID)
            return s.telegram_chat_id if s else None

    def _reply(self, chat_id, text: str):
        telegram_api("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML"})

    def _handle(self, upd: dict):
        if "callback_query" in upd:
            cq = upd["callback_query"]
            chat_id = str(cq.get("message", {}).get("chat", {}).get("id", ""))
            data = cq.get("data") or ""
            if data.startswith("ack:") and chat_id == (self._allowed_chat() or ""):
                with session_scope() as db:
                    n = acknowledge(db, int(data.split(":", 1)[1]), via="telegram_button")
                telegram_api("answerCallbackQuery", {"callback_query_id": cq["id"],
                                                     "text": "Acknowledged ✅" if n else "Already acknowledged"})
            else:
                telegram_api("answerCallbackQuery", {"callback_query_id": cq["id"], "text": "Not allowed"})
            return
        msg = upd.get("message") or {}
        chat_id = str(msg.get("chat", {}).get("id", ""))
        text = (msg.get("text") or "").strip().split("@")[0].lower()
        if not chat_id or not text.startswith("/"):
            return
        if text in ("/start", "/id"):
            self._reply(chat_id, f"👋 Your Telegram chat ID is <code>{chat_id}</code>\n"
                                 "Paste it into Settings → Telegram chat ID on your stock alert website.")
            return
        if chat_id != (self._allowed_chat() or ""):
            self._reply(chat_id, "This bot only answers its owner. Save your chat ID in Settings first (send /id).")
            return
        if text == "/ack":
            with session_scope() as db:
                n = acknowledge(db, None, via="telegram_command")
            self._reply(chat_id, f"✅ Acknowledged {n} open alert(s).")
        elif text == "/alerts":
            with session_scope() as db:
                rows = db.scalars(select(Alert).where(Alert.status == "active")).all()
                lines = [f"• {a.stock.nse_symbol or a.stock.bse_code} {a.condition} ₹{a.target_price:,.2f}"
                         f" (last ₹{a.last_price:,.2f})" if a.last_price else
                         f"• {a.stock.nse_symbol or a.stock.bse_code} {a.condition} ₹{a.target_price:,.2f}" for a in rows]
            self._reply(chat_id, "<b>Active alerts</b>\n" + ("\n".join(lines) if lines else "None"))
        elif text == "/status":
            with session_scope() as db:
                hb = db.get(WorkerHeartbeat, "monitor")
                ms = get_state(db, "last_market_status") or {}
                age = int((utcnow() - hb.last_beat).total_seconds()) if hb else None
            self._reply(chat_id, f"Monitor: {'running' if hb else 'not running'}"
                                 f"{f' (last check {age}s ago, {hb.cycles} cycles)' if hb else ''}\n"
                                 f"Market: {ms.get('status', 'unknown')} - {ms.get('message', '')}")
        else:
            self._reply(chat_id, "Commands: /ack, /alerts, /status, /id")
