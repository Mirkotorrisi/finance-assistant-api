"""Auth settings read from the environment."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import List, Optional

SESSION_COOKIE = "fa_session"
SECRET_FILE = "auth-secret"
MIN_SECRET_BYTES = 32

_cached_secret: Optional[str] = None


def is_production() -> bool:
    return os.getenv("ENVIRONMENT", "development").strip().lower() == "production"


def auth_mode() -> str:
    """``off`` | ``on``. Production is always ``on``; elsewhere ``FINANCE_AUTH_MODE`` decides (default ``off``)."""
    if is_production():
        return "on"
    value = os.getenv("FINANCE_AUTH_MODE", "off").strip().lower()
    if value in ("on", "1", "true", "yes", "required"):
        return "on"
    if value in ("off", "0", "false", "no", ""):
        return "off"
    raise ValueError(f"FINANCE_AUTH_MODE={value!r}: use 'on' or 'off'")


def auth_enabled() -> bool:
    return auth_mode() == "on"


def secrets_dir() -> Path:
    return Path(os.getenv("FINANCE_SECRETS_DIR", str(Path.home() / ".finance-assistant" / "secrets")))


def auth_secret() -> str:
    """The HS256 key shared with the gateway.

    ``FINANCE_AUTH_SECRET`` when set (production requires it, at least 32 bytes); otherwise, in development, a random
    key generated once and kept in ``<secrets dir>/auth-secret`` (0700 / 0600) so sessions survive restarts and the
    launcher can hand the same key to the gateway.
    """
    global _cached_secret
    env = os.getenv("FINANCE_AUTH_SECRET", "").strip()
    if env:
        if len(env.encode()) < MIN_SECRET_BYTES:
            raise RuntimeError(f"FINANCE_AUTH_SECRET must be at least {MIN_SECRET_BYTES} bytes")
        return env
    if is_production():
        raise RuntimeError("FINANCE_AUTH_SECRET is required in production (ENVIRONMENT=production)")
    if _cached_secret:
        return _cached_secret
    path = secrets_dir() / SECRET_FILE
    if path.exists():
        value = path.read_text().strip()
        if len(value.encode()) >= MIN_SECRET_BYTES:
            _cached_secret = value
            return value
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    value = secrets.token_urlsafe(48)
    path.write_text(value)
    os.chmod(path, 0o600)
    _cached_secret = value
    return value


def reset_secret_cache() -> None:
    global _cached_secret
    _cached_secret = None


def session_days() -> int:
    return max(1, int(os.getenv("FINANCE_SESSION_DAYS", "14")))


def cookie_secure(request_is_https: bool) -> bool:
    if is_production() or request_is_https:
        return True
    return os.getenv("FINANCE_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")


def allowed_origins() -> List[str]:
    """Browser origins this service trusts: ``FINANCE_CORS_ORIGINS`` (comma-separated) else the UI's URL
    (``FINANCE_UI_URL``, set by the launcher) in both its ``localhost`` and ``127.0.0.1`` spellings. Used for CORS
    and for the CSRF check on cookie-authenticated writes. Never ``*``."""
    explicit = os.getenv("FINANCE_CORS_ORIGINS", "").strip()
    if explicit:
        return [o.strip().rstrip("/") for o in explicit.split(",") if o.strip()]
    ui_url = os.getenv("FINANCE_UI_URL", "http://localhost:3000").rstrip("/")
    origins = {ui_url}
    for a, b in (("localhost", "127.0.0.1"), ("127.0.0.1", "localhost")):
        if f"//{a}:" in ui_url or ui_url.endswith(f"//{a}"):
            origins.add(ui_url.replace(f"//{a}", f"//{b}", 1))
    return sorted(origins)


def validate_at_startup() -> None:
    """Fail fast on a misconfiguration (called from the app lifespan)."""
    auth_mode()
    if auth_enabled():
        auth_secret()
