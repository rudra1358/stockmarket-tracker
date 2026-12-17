"""
Central configuration.

Every secret (API keys, bot tokens, passwords) is read ONLY from environment
variables (or a local `.env` file that is git-ignored). Nothing secret is ever
stored in the database or sent to the browser.

Non-secret, user-editable preferences (phone number, Telegram chat id, alert
sound ...) live in the `user_settings` table and are edited from the Settings page.
"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent          # .../backend
PROJECT_DIR = BASE_DIR.parent                         # .../indian-stock-alert
FRONTEND_DIR = PROJECT_DIR / "frontend"
DATA_DIR = PROJECT_DIR / "data"                       # SQLite file, logs, caches

load_dotenv(PROJECT_DIR / ".env")


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _str(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


@dataclass(frozen=True)
class Config:
    # ---- app / security -------------------------------------------------
    app_password: str = field(default_factory=lambda: _str("APP_PASSWORD"))
    secret_key: str = field(default_factory=lambda: _str("SECRET_KEY"))
    cookie_secure: bool = field(default_factory=lambda: _bool("COOKIE_SECURE", False))
    # On a public host the API stays locked until APP_PASSWORD is set.
    # Render (RENDER) and Hugging Face Spaces (SPACE_ID) set these automatically, so they count as public.
    require_password: bool = field(default_factory=lambda: bool(os.getenv("SPACE_ID") or os.getenv("RENDER")) or _bool("REQUIRE_PASSWORD", False))
    database_url: str = field(default_factory=lambda: _str("DATABASE_URL"))
    log_level: str = field(default_factory=lambda: _str("LOG_LEVEL", "INFO"))
    host: str = field(default_factory=lambda: _str("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _int("PORT", 8000))

    # Run the monitoring engine inside the web process (simple single-process
    # deploy). Set to false if you run `python -m backend.workers.monitor_worker`
    # as a separate service instead.
    run_monitor_in_process: bool = field(default_factory=lambda: _bool("RUN_MONITOR_IN_PROCESS", True))

    # ---- market data ----------------------------------------------------
    # auto | nse_public | angelone | simulated
    market_data_provider: str = field(default_factory=lambda: _str("MARKET_DATA_PROVIDER", "auto").lower())
    # Minimum seconds between two requests to nseindia.com (be polite!)
    nse_min_request_interval: float = field(default_factory=lambda: _float("NSE_MIN_REQUEST_INTERVAL", 0.6))
    # How often the market-wide snapshot (all stocks) is refreshed while open
    snapshot_interval_sec: int = field(default_factory=lambda: _int("SNAPSHOT_INTERVAL_SEC", 60))
    # A quote older than this (while the market is open) is treated as stale
    stale_after_sec: int = field(default_factory=lambda: _int("STALE_AFTER_SEC", 180))
    # Weekly re-sync of the NSE/BSE listed-company universe
    universe_sync_days: int = field(default_factory=lambda: _int("UNIVERSE_SYNC_DAYS", 7))

    # Angel One SmartAPI (free with an Angel One account)
    angel_api_key: str = field(default_factory=lambda: _str("ANGEL_API_KEY"))
    angel_client_code: str = field(default_factory=lambda: _str("ANGEL_CLIENT_CODE"))
    angel_pin: str = field(default_factory=lambda: _str("ANGEL_PIN"))
    angel_totp_secret: str = field(default_factory=lambda: _str("ANGEL_TOTP_SECRET"))

    # ---- notification providers (secrets) ------------------------------
    telegram_bot_token: str = field(default_factory=lambda: _str("TELEGRAM_BOT_TOKEN"))
    twilio_account_sid: str = field(default_factory=lambda: _str("TWILIO_ACCOUNT_SID"))
    twilio_auth_token: str = field(default_factory=lambda: _str("TWILIO_AUTH_TOKEN"))
    twilio_from_number: str = field(default_factory=lambda: _str("TWILIO_FROM_NUMBER"))
    smtp_host: str = field(default_factory=lambda: _str("SMTP_HOST", "smtp.gmail.com"))
    smtp_port: int = field(default_factory=lambda: _int("SMTP_PORT", 587))
    smtp_user: str = field(default_factory=lambda: _str("SMTP_USER"))
    smtp_password: str = field(default_factory=lambda: _str("SMTP_PASSWORD"))
    smtp_from: str = field(default_factory=lambda: _str("SMTP_FROM"))
    ntfy_server: str = field(default_factory=lambda: _str("NTFY_SERVER", "https://ntfy.sh").rstrip("/"))
    ntfy_token: str = field(default_factory=lambda: _str("NTFY_TOKEN"))
    whatsapp_token: str = field(default_factory=lambda: _str("WHATSAPP_TOKEN"))
    whatsapp_phone_number_id: str = field(default_factory=lambda: _str("WHATSAPP_PHONE_NUMBER_ID"))
    whatsapp_template_name: str = field(default_factory=lambda: _str("WHATSAPP_TEMPLATE_NAME"))
    whatsapp_template_lang: str = field(default_factory=lambda: _str("WHATSAPP_TEMPLATE_LANG", "en"))
    callmebot_enabled: bool = field(default_factory=lambda: _bool("CALLMEBOT_ENABLED", True))

    def resolved_database_url(self) -> str:
        if self.database_url:
            url = self.database_url.strip()
            # Neon/Render/Heroku hand out postgres:// or postgresql:// URLs; SQLAlchemy needs the driver named
            for prefix in ("postgres://", "postgresql://"):
                if url.startswith(prefix):
                    return "postgresql+psycopg://" + url[len(prefix):]
            return url
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{(DATA_DIR / 'stock_alerts.db').as_posix()}"

    def resolved_secret_key(self) -> str:
        """SECRET_KEY signs login cookies. If unset we persist a random one
        in data/.secret_key so sessions survive restarts."""
        if self.secret_key:
            return self.secret_key
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        key_file = DATA_DIR / ".secret_key"
        if key_file.exists():
            return key_file.read_text().strip()
        key = secrets.token_hex(32)
        key_file.write_text(key)
        try:
            key_file.chmod(0o600)
        except OSError:
            pass
        return key

    # Which integrations have their secrets present (booleans only - never values)
    def configured_integrations(self) -> dict[str, bool]:
        return {
            "telegram": bool(self.telegram_bot_token),
            "twilio_call": bool(self.twilio_account_sid and self.twilio_auth_token and self.twilio_from_number),
            "callmebot_call": self.callmebot_enabled,
            "email": bool(self.smtp_host and self.smtp_user and self.smtp_password),
            "ntfy": bool(self.ntfy_server),
            "whatsapp": bool(self.whatsapp_token and self.whatsapp_phone_number_id and self.whatsapp_template_name),
            "angelone": bool(self.angel_api_key and self.angel_client_code and self.angel_pin and self.angel_totp_secret),
            "browser": True,
            "sound": True,
        }


config = Config()
