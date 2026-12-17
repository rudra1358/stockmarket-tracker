"""Request validation (Pydantic). Invalid input is rejected with HTTP 422 + a clear message."""
from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from .services.channels import ALL_CHANNELS

Condition = Literal["above", "below", "reaches", "pct_up", "pct_down"]
Exchange = Literal["NSE", "BSE"]
SOUNDS = ("siren", "alarm", "beacon", "chime", "pulse")


def _clean_channels(v: list[str]) -> list[str]:
    bad = [c for c in v if c not in ALL_CHANNELS]
    if bad:
        raise ValueError(f"unknown channel(s): {', '.join(bad)}")
    return list(dict.fromkeys(v))


class AlertIn(BaseModel):
    stock_id: int
    exchange: Exchange = "NSE"
    condition: Condition
    target_price: Optional[float] = Field(default=None, gt=0, lt=10_000_000)
    percent: Optional[float] = Field(default=None, gt=0, le=1000)
    base_price: Optional[float] = Field(default=None, gt=0, lt=10_000_000)
    channels: list[str] = Field(min_length=1)
    frequency: Literal["once", "recurring"] = "once"
    cooldown_minutes: int = Field(default=30, ge=0, le=1440)
    note: Optional[str] = Field(default=None, max_length=255)

    _ch = field_validator("channels")(_clean_channels)

    @model_validator(mode="after")
    def _check(self):
        if self.condition in ("above", "below", "reaches") and not self.target_price:
            raise ValueError("target_price is required for this condition")
        if self.condition in ("pct_up", "pct_down") and not self.percent:
            raise ValueError("percent is required for percentage alerts")
        if self.condition == "pct_down" and self.percent and self.percent >= 100:
            raise ValueError("a fall must be less than 100%")
        return self


class AlertUpdate(BaseModel):
    condition: Optional[Condition] = None
    target_price: Optional[float] = Field(default=None, gt=0, lt=10_000_000)
    percent: Optional[float] = Field(default=None, gt=0, le=1000)
    base_price: Optional[float] = Field(default=None, gt=0, lt=10_000_000)
    channels: Optional[list[str]] = None
    frequency: Optional[Literal["once", "recurring"]] = None
    cooldown_minutes: Optional[int] = Field(default=None, ge=0, le=1440)
    note: Optional[str] = Field(default=None, max_length=255)
    exchange: Optional[Exchange] = None

    @field_validator("channels")
    @classmethod
    def _chans(cls, v):
        if v is None:
            return v
        if not v:
            raise ValueError("choose at least one notification method")
        return _clean_channels(v)


class SettingsIn(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    email: Optional[str] = Field(default=None, max_length=255)
    phone_number: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    callmebot_username: Optional[str] = None
    ntfy_topic: Optional[str] = None
    whatsapp_number: Optional[str] = None
    default_channels: Optional[list[str]] = None
    alert_sound: Optional[Literal["siren", "alarm", "beacon", "chime", "pulse"]] = None
    volume: Optional[int] = Field(default=None, ge=0, le=100)
    reminder_interval_min: Optional[int] = Field(default=None, ge=1, le=120)
    max_reminders: Optional[int] = Field(default=None, ge=0, le=20)
    call_max_attempts: Optional[int] = Field(default=None, ge=1, le=5)
    call_retry_interval_min: Optional[int] = Field(default=None, ge=1, le=30)
    voice_language: Optional[Literal["en-IN", "hi-IN"]] = None
    poll_interval_sec: Optional[int] = Field(default=None, ge=5, le=300)
    closed_market_interval_sec: Optional[int] = Field(default=None, ge=60, le=3600)
    data_provider: Optional[Literal["auto", "nse_public", "angelone", "simulated"]] = None
    theme: Optional[Literal["dark", "light"]] = None

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        if v in (None, ""):
            return v
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", v.strip()):
            raise ValueError("invalid email address")
        return v.strip()

    @field_validator("phone_number", "whatsapp_number")
    @classmethod
    def _phone(cls, v):
        if v in (None, ""):
            return v
        v = re.sub(r"[\s-]", "", v)
        if re.fullmatch(r"\d{10}", v):          # Indian mobile without country code
            v = "+91" + v
        if not re.fullmatch(r"\+[1-9]\d{7,14}", v):
            raise ValueError("use international format, e.g. +919876543210")
        return v

    @field_validator("telegram_chat_id")
    @classmethod
    def _chat(cls, v):
        if v in (None, ""):
            return v
        if not re.fullmatch(r"-?\d{3,20}", v.strip()):
            raise ValueError("Telegram chat ID is a number - send /id to your bot to get it")
        return v.strip()

    @field_validator("callmebot_username")
    @classmethod
    def _cmb(cls, v):
        if v in (None, ""):
            return v
        v = v.strip()
        if not re.fullmatch(r"@?[A-Za-z0-9_]{5,32}|\+?\d{10,15}", v):
            raise ValueError("enter your Telegram @username (or phone number with country code)")
        return v

    @field_validator("ntfy_topic")
    @classmethod
    def _ntfy(cls, v):
        if v in (None, ""):
            return v
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", v.strip()):
            raise ValueError("topic: 8-64 letters/digits/-/_ (make it hard to guess - anyone with it can read alerts)")
        return v.strip()

    @field_validator("default_channels")
    @classmethod
    def _defch(cls, v):
        return None if v is None else _clean_channels(v)


class LoginIn(BaseModel):
    password: str = Field(max_length=256)


class DisplayedIn(BaseModel):
    history_ids: list[int] = Field(max_length=50)


class SimulatePriceIn(BaseModel):
    stock_id: int
    exchange: Exchange = "NSE"
    price: Optional[float] = Field(default=None, gt=0, lt=10_000_000)   # None = back to random walk


class WatchIn(BaseModel):
    stock_id: int
