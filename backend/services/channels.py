"""
Notification channels. Each `send()` returns a ChannelResult describing what the
PROVIDER actually said - we never report success the provider didn't confirm.

  status "delivered" : provider confirmed delivery (Telegram API ok, etc.)
  status "sent"      : provider accepted it, delivery not (yet) confirmable
  status "failed"    : provider error; `retryable` says if a retry might help
  status "skipped"   : channel not configured (missing secret or user setting)

Free options for reaching you when you're away from the computer:
  telegram        Telegram Bot API                     free, unlimited for personal use
  callmebot_call  Telegram VOICE CALL via CallMeBot    free personal-use service (3rd party)
  ntfy            ntfy.sh urgent push to your phone    free, open source
  email           Gmail SMTP with an App Password      free
Paid / limited:
  twilio_call     real phone call to your mobile       trial credit only, then paid
  whatsapp        WhatsApp Business Cloud API          per-message fees for alerts
"""
from __future__ import annotations

import html
import logging
import re
import smtplib
import ssl
import threading
import time
from dataclasses import dataclass, field
from email.header import Header
from email.message import EmailMessage
from typing import Optional
from xml.sax.saxutils import escape as xml_escape

import httpx

from ..config import config

log = logging.getLogger(__name__)
HTTP_TIMEOUT = 20


@dataclass
class ChannelResult:
    status: str
    provider_ref: Optional[str] = None
    error: Optional[str] = None
    retryable: bool = False


@dataclass
class NotificationContext:
    """Everything a channel needs. Built by the dispatcher."""
    kind: str                         # alert | reminder | test
    title: str
    text: str                         # plain text, multi-line
    html_text: str                    # Telegram-HTML version
    voice: str                        # sentence read out on calls
    trigger_id: Optional[int] = None
    alert_id: Optional[int] = None
    user: dict = field(default_factory=dict)       # phone, email, telegram_chat_id ...
    prefs: dict = field(default_factory=dict)      # call attempts, voice language ...
    extra: dict = field(default_factory=dict)      # structured data for whatsapp/browser


def _missing(what: str) -> ChannelResult:
    return ChannelResult("skipped", error=f"Not configured: {what}")


# ---------------------------------------------------------------- Telegram
def telegram_api(method: str, payload: dict, timeout: float = HTTP_TIMEOUT) -> dict:
    url = f"https://api.telegram.org/bot{config.telegram_bot_token}/{method}"
    r = httpx.post(url, json=payload, timeout=timeout)
    try:
        return r.json()
    except ValueError:
        return {"ok": False, "description": f"HTTP {r.status_code}", "error_code": r.status_code}


def send_telegram(ctx: NotificationContext) -> ChannelResult:
    chat_id = ctx.user.get("telegram_chat_id")
    if not config.telegram_bot_token:
        return _missing("TELEGRAM_BOT_TOKEN in .env")
    if not chat_id:
        return _missing("Telegram chat ID in Settings")
    payload = {"chat_id": chat_id, "text": ctx.html_text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if ctx.trigger_id and ctx.kind in ("alert", "reminder"):
        payload["reply_markup"] = {"inline_keyboard": [[
            {"text": "✅ Acknowledge (stop reminders)", "callback_data": f"ack:{ctx.trigger_id}"}]]}
    try:
        data = telegram_api("sendMessage", payload)
    except httpx.HTTPError as e:
        return ChannelResult("failed", error=f"network: {e}", retryable=True)
    if data.get("ok"):
        return ChannelResult("delivered", provider_ref=str(data["result"]["message_id"]))
    code = data.get("error_code")
    return ChannelResult("failed", error=f"Telegram: {data.get('description')}",
                         retryable=code in (429, 500, 502, 503, 504))


# ---------------------------------------------------------------- CallMeBot (Telegram voice call)
# CallMeBot refuses a second call to the same user placed too soon after the
# previous one ("ERROR: Two calls to the same user ... within ..."). Calls are
# therefore placed one at a time, and a refused alert call waits and tries again.
_CALLMEBOT_LOCK = threading.Lock()
CALLMEBOT_BUSY_WAIT_SEC = 60      # pause before trying a refused call again
CALLMEBOT_BUSY_RETRIES = 2        # so a refused alert call is retried for about 2 minutes


def _callmebot_message(page: str) -> str:
    """Readable text of CallMeBot's HTML answer.

    The page carries a Google Analytics <script>; only removing the tags would
    leave that code in front of the real message and push the message out of
    the stored error text.
    """
    text = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>", " ", page or "")
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    m = re.search(r"\berror\b.*", text, re.IGNORECASE)
    return m.group(0) if m else text


def _callmebot_too_soon(msg: str) -> bool:
    low = msg.lower()
    return "two calls" in low or "too many" in low


def send_callmebot_call(ctx: NotificationContext) -> ChannelResult:
    user = (ctx.user.get("callmebot_username") or "").strip()
    if not config.callmebot_enabled:
        return _missing("CALLMEBOT_ENABLED=true in .env")
    if not user:
        return _missing("Telegram @username for voice calls in Settings")
    if not user.startswith("@") and not user.lstrip("+").isdigit():
        user = "@" + user
    lang = "en-IN-Standard-A" if ctx.prefs.get("voice_language", "en-IN") == "en-IN" else "hi-IN-Standard-A"
    params = {"source": "web", "user": user, "text": ctx.voice[:250], "lang": lang, "rpt": "2"}
    # A test answers at once; a real alert may wait for CallMeBot's limit to pass.
    busy_retries = 0 if ctx.kind == "test" else CALLMEBOT_BUSY_RETRIES
    with _CALLMEBOT_LOCK:  # one call at a time, so two alerts firing together don't collide
        for attempt in range(busy_retries + 1):
            try:
                r = httpx.get("https://api.callmebot.com/start.php", params=params, timeout=40)
            except httpx.HTTPError as e:
                return ChannelResult("failed", error=f"network: {e}", retryable=True)
            msg = _callmebot_message(r.text)
            if _callmebot_too_soon(msg) and attempt < busy_retries:
                log.info("CallMeBot is busy (%s) - trying again in %ss", msg[:80], CALLMEBOT_BUSY_WAIT_SEC)
                time.sleep(CALLMEBOT_BUSY_WAIT_SEC)
                continue
            break
    low = msg.lower()
    bad = ("not authorized", "not authorised", "error", "invalid", "blocked", "too many", "not found",
           "missing", "not allowed")
    if r.status_code != 200 or any(b in low for b in bad):
        error = f"CallMeBot HTTP {r.status_code}: {msg[:200]}"
        if _callmebot_too_soon(msg):
            error += " (CallMeBot allows only one call to you at a time - wait a minute and try again)"
        return ChannelResult("failed", error=error, retryable=r.status_code >= 500)
    # CallMeBot only tells us the call was queued, not that you answered it.
    return ChannelResult("sent", provider_ref=msg[:120] or "queued")


# ---------------------------------------------------------------- Twilio (real phone call)
def _twilio_auth():
    return (config.twilio_account_sid, config.twilio_auth_token)


def send_twilio_call(ctx: NotificationContext) -> ChannelResult:
    phone = (ctx.user.get("phone_number") or "").strip()
    if not config.configured_integrations()["twilio_call"]:
        return _missing("TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN / TWILIO_FROM_NUMBER in .env")
    if not phone:
        return _missing("mobile number in Settings")
    lang = ctx.prefs.get("voice_language", "en-IN")
    say = xml_escape(ctx.voice)
    twiml = (f'<Response><Pause length="1"/><Say language="{lang}">{say}</Say><Pause length="1"/>'
             f'<Say language="{lang}">I repeat. {say}</Say></Response>')
    url = f"https://api.twilio.com/2010-04-01/Accounts/{config.twilio_account_sid}/Calls.json"
    try:
        r = httpx.post(url, auth=_twilio_auth(), timeout=HTTP_TIMEOUT,
                       data={"To": phone, "From": config.twilio_from_number, "Twiml": twiml})
    except httpx.HTTPError as e:
        return ChannelResult("failed", error=f"network: {e}", retryable=True)
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code in (200, 201) and data.get("sid"):
        # 'queued' - the monitor later asks Twilio whether the call was answered.
        return ChannelResult("sent", provider_ref=data["sid"])
    return ChannelResult("failed", error=f"Twilio HTTP {r.status_code}: {data.get('message') or r.text[:200]}",
                         retryable=r.status_code >= 500)


def twilio_call_status(sid: str) -> Optional[str]:
    """queued | ringing | in-progress | completed | busy | failed | no-answer | canceled"""
    url = f"https://api.twilio.com/2010-04-01/Accounts/{config.twilio_account_sid}/Calls/{sid}.json"
    try:
        r = httpx.get(url, auth=_twilio_auth(), timeout=HTTP_TIMEOUT)
        return r.json().get("status") if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


# ---------------------------------------------------------------- Email
def send_email(ctx: NotificationContext) -> ChannelResult:
    to = (ctx.user.get("email") or "").strip()
    if not config.configured_integrations()["email"]:
        return _missing("SMTP_HOST / SMTP_USER / SMTP_PASSWORD in .env")
    if not to:
        return _missing("email address in Settings")
    msg = EmailMessage()
    msg["Subject"] = ctx.title
    msg["From"] = config.smtp_from or config.smtp_user
    msg["To"] = to
    msg.set_content(ctx.text + "\n\n-- Indian Stock Alert (your self-hosted monitor)")
    try:
        if config.smtp_port == 465:
            with smtplib.SMTP_SSL(config.smtp_host, 465, timeout=HTTP_TIMEOUT, context=ssl.create_default_context()) as s:
                s.login(config.smtp_user, config.smtp_password)
                refused = s.send_message(msg)
        else:
            with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=HTTP_TIMEOUT) as s:
                s.starttls(context=ssl.create_default_context())
                s.login(config.smtp_user, config.smtp_password)
                refused = s.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        return ChannelResult("failed", error=f"SMTP login failed (use a Gmail App Password): {e.smtp_error!r}")
    except (smtplib.SMTPException, OSError) as e:
        return ChannelResult("failed", error=f"SMTP: {e}", retryable=True)
    if refused:
        return ChannelResult("failed", error=f"SMTP refused recipients: {refused}")
    # Accepted by the mail server; inbox delivery can't be confirmed via SMTP.
    return ChannelResult("sent", provider_ref="accepted by SMTP server")


# ---------------------------------------------------------------- ntfy (urgent phone push)
def send_ntfy(ctx: NotificationContext) -> ChannelResult:
    topic = (ctx.user.get("ntfy_topic") or "").strip()
    if not topic:
        return _missing("ntfy topic in Settings")
    # RFC 2047 keeps ₹ and emoji intact in an HTTP header (ntfy decodes it)
    headers = {"Title": Header(ctx.title or "Stock alert", "utf-8").encode(),
               # Tests use the same priority as real alerts, so the phone plays the
               # same alarm sound you set up in the ntfy app for urgent messages.
               "Priority": "urgent",
               "Tags": "rotating_light,chart_with_upwards_trend"}
    if config.ntfy_token:
        headers["Authorization"] = f"Bearer {config.ntfy_token}"
    try:
        r = httpx.post(f"{config.ntfy_server}/{topic}", content=ctx.text.encode("utf-8"),
                       headers=headers, timeout=HTTP_TIMEOUT)
    except httpx.HTTPError as e:
        return ChannelResult("failed", error=f"network: {e}", retryable=True)
    if r.status_code == 200:
        try:
            ref = r.json().get("id")
        except ValueError:
            ref = None
        return ChannelResult("sent", provider_ref=ref)
    return ChannelResult("failed", error=f"ntfy HTTP {r.status_code}: {r.text[:200]}",
                         retryable=r.status_code in (429, 500, 502, 503))


# ---------------------------------------------------------------- WhatsApp (official Cloud API)
def send_whatsapp(ctx: NotificationContext) -> ChannelResult:
    to = re.sub(r"[^\d]", "", ctx.user.get("whatsapp_number") or ctx.user.get("phone_number") or "")
    if not config.configured_integrations()["whatsapp"]:
        return _missing("WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID / WHATSAPP_TEMPLATE_NAME in .env")
    if not to:
        return _missing("WhatsApp number in Settings")
    e = ctx.extra
    params = [e.get("stock", "-"), e.get("target", "-"), e.get("price", "-"), e.get("condition", "-"), e.get("time", "-")]
    body = {
        "messaging_product": "whatsapp", "to": to, "type": "template",
        "template": {"name": config.whatsapp_template_name, "language": {"code": config.whatsapp_template_lang},
                     "components": [{"type": "body", "parameters": [{"type": "text", "text": str(p)} for p in params]}]},
    }
    url = f"https://graph.facebook.com/v21.0/{config.whatsapp_phone_number_id}/messages"
    try:
        r = httpx.post(url, json=body, headers={"Authorization": f"Bearer {config.whatsapp_token}"}, timeout=HTTP_TIMEOUT)
        data = r.json()
    except (httpx.HTTPError, ValueError) as ex:
        return ChannelResult("failed", error=f"WhatsApp: {ex}", retryable=True)
    msgs = data.get("messages") or []
    if r.status_code == 200 and msgs:
        return ChannelResult("sent", provider_ref=msgs[0].get("id"))
    err = (data.get("error") or {}).get("message") or r.text[:200]
    return ChannelResult("failed", error=f"WhatsApp HTTP {r.status_code}: {err}", retryable=r.status_code >= 500)


CHANNEL_SENDERS = {
    "telegram": send_telegram,
    "callmebot_call": send_callmebot_call,
    "twilio_call": send_twilio_call,
    "email": send_email,
    "ntfy": send_ntfy,
    "whatsapp": send_whatsapp,
}
# 'browser' and 'sound' are delivered to open browser tabs through the event stream.
BROWSER_CHANNELS = ("browser", "sound")
ALL_CHANNELS = list(CHANNEL_SENDERS) + list(BROWSER_CHANNELS)

CHANNEL_LABELS = {
    "sound": "Loud sound (browser)", "browser": "Desktop notification (browser)", "telegram": "Telegram message",
    "callmebot_call": "Telegram voice call (CallMeBot, free)", "twilio_call": "Phone call (Twilio)",
    "email": "Email", "ntfy": "Phone push (ntfy, free)", "whatsapp": "WhatsApp (Cloud API)",
}
