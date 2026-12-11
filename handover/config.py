"""Configuration is read from environment variables only."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


class ConfigError(RuntimeError):
    """Raised when the environment cannot produce a usable configuration."""


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:  # pragma: no cover - defensive
        raise ConfigError(f"{name} must be an integer") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    phone_key: str
    phone_key_previous: tuple[str, ...] = ()
    app_env: str = ""
    identity_mode: str = "gateway"
    gateway_token: str = ""
    event_signing_secret: str = ""
    replay_window_seconds: int = 300
    max_page_size: int = 100
    crm_stub_mode: str = "ok"
    fixture_dir: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = os.environ.get("HANDOVER_DATABASE_URL", "").strip()
        if not database_url:
            raise ConfigError("HANDOVER_DATABASE_URL is not set")
        phone_key = os.environ.get("HANDOVER_PHONE_KEY", "").strip()
        if not phone_key:
            raise ConfigError("HANDOVER_PHONE_KEY is not set")
        # Retired keys, newest first: decryption falls back through them so a
        # value written before a rotation still resolves while it is re-encrypted.
        phone_key_previous = tuple(
            item.strip()
            for item in os.environ.get("HANDOVER_PHONE_KEY_PREV", "").split(",")
            if item.strip()
        )
        app_env = os.environ.get("APP_ENV", "").strip().lower()
        identity_mode = os.environ.get("HANDOVER_IDENTITY_MODE", "gateway").strip().lower()
        if identity_mode not in ("gateway", "dev"):
            raise ConfigError("HANDOVER_IDENTITY_MODE must be gateway or dev")
        # Header-only identity is a local development aid. It must be opted
        # into explicitly and is refused in a production environment.
        if identity_mode == "dev" and app_env in ("production", "prod"):
            raise ConfigError(
                "HANDOVER_IDENTITY_MODE=dev is refused when APP_ENV=production"
            )
        crm_stub_mode = os.environ.get("HANDOVER_CRM_STUB_MODE", "ok").strip().lower()
        if crm_stub_mode not in ("ok", "fail"):
            raise ConfigError("HANDOVER_CRM_STUB_MODE must be ok or fail")
        fixture_dir = os.environ.get("HANDOVER_FIXTURE_DIR", "").strip()
        if not fixture_dir:
            fixture_dir = str(Path(__file__).resolve().parents[1] / "fixtures")
        replay_window = _positive_int("HANDOVER_REPLAY_WINDOW_SECONDS", 300)
        return cls(
            database_url=database_url,
            phone_key=phone_key,
            phone_key_previous=phone_key_previous,
            app_env=app_env,
            identity_mode=identity_mode,
            gateway_token=os.environ.get("HANDOVER_GATEWAY_TOKEN", "").strip(),
            event_signing_secret=os.environ.get(
                "HANDOVER_EVENT_SIGNING_SECRET", ""
            ).strip(),
            replay_window_seconds=replay_window,
            max_page_size=_positive_int("HANDOVER_MAX_PAGE_SIZE", 100),
            crm_stub_mode=crm_stub_mode,
            fixture_dir=fixture_dir,
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()
