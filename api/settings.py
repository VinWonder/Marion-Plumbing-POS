"""API configuration (environment variables / .env at the project root)."""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field

from ml.config import settings as ml_settings  # also loads .env


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in _env(name, default).split(",") if item.strip()]


def _bool(name: str, default: bool = False) -> bool:
    return _env(name, str(default)).lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class ApiSettings:
    app_env: str = field(default_factory=lambda: _env("APP_ENV", "development"))
    database_url: str = ml_settings.database_url
    db_schema: str = ml_settings.db_schema
    db_pool_min: int = field(default_factory=lambda: int(_env("DB_POOL_MIN", "2")))
    db_pool_max: int = field(default_factory=lambda: int(_env("DB_POOL_MAX", "10")))
    cors_origins: list[str] = field(default_factory=lambda: _list(
        "CORS_ORIGINS", "http://localhost:5500,http://127.0.0.1:5500,http://localhost:8080"))

    # Signing key for checkout quotes and order access tokens. MUST be set (and stable) in production.
    signing_secret: str = field(default_factory=lambda: _env("SIGNING_SECRET"))
    quote_ttl_minutes: int = field(default_factory=lambda: int(_env("QUOTE_TTL_MINUTES", "15")))
    reservation_minutes_mpesa: int = field(default_factory=lambda: int(_env("RESERVATION_MINUTES_MPESA", "20")))
    reservation_minutes_whatsapp: int = field(default_factory=lambda: int(_env("RESERVATION_MINUTES_WHATSAPP", "180")))
    admin_api_key: str = field(default_factory=lambda: _env("ADMIN_API_KEY"))

    # Client IP / geolocation. Behind Cloudflare enable "visitor location headers" and TRUST_PROXY=true.
    trust_proxy: bool = field(default_factory=lambda: _bool("TRUST_PROXY", False))
    geo_lat_header: str = field(default_factory=lambda: _env("GEO_LAT_HEADER", "cf-iplatitude"))
    geo_lng_header: str = field(default_factory=lambda: _env("GEO_LNG_HEADER", "cf-iplongitude"))

    default_branch_code: str = field(default_factory=lambda: _env("DEFAULT_BRANCH_CODE", "NYM"))
    delivery_margin: float = field(default_factory=lambda: float(_env("DELIVERY_MARGIN", "1.12")))
    dispatch_lead_hours: float = field(default_factory=lambda: float(_env("DISPATCH_LEAD_HOURS", "2")))

    # M-Pesa Daraja
    mpesa_env: str = field(default_factory=lambda: _env("MPESA_ENV", "mock"))      # mock | sandbox | production
    mpesa_consumer_key: str = field(default_factory=lambda: _env("MPESA_CONSUMER_KEY"))
    mpesa_consumer_secret: str = field(default_factory=lambda: _env("MPESA_CONSUMER_SECRET"))
    mpesa_shortcode: str = field(default_factory=lambda: _env("MPESA_SHORTCODE", "174379"))
    mpesa_passkey: str = field(default_factory=lambda: _env("MPESA_PASSKEY"))
    mpesa_transaction_type: str = field(default_factory=lambda: _env("MPESA_TRANSACTION_TYPE", "CustomerPayBillOnline"))
    mpesa_callback_base_url: str = field(default_factory=lambda: _env("MPESA_CALLBACK_BASE_URL", "http://localhost:8000"))
    mpesa_callback_token: str = field(default_factory=lambda: _env("MPESA_CALLBACK_TOKEN"))
    mpesa_ip_allowlist: list[str] = field(default_factory=lambda: _list("MPESA_IP_ALLOWLIST"))

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def mpesa_base_url(self) -> str:
        return "https://api.safaricom.co.ke" if self.mpesa_env == "production" else "https://sandbox.safaricom.co.ke"


def load_settings() -> ApiSettings:
    s = ApiSettings()
    missing = []
    if s.is_production:
        if len(s.signing_secret) < 32:
            missing.append("SIGNING_SECRET (>= 32 chars)")
        if not s.mpesa_callback_token:
            missing.append("MPESA_CALLBACK_TOKEN")
        if s.mpesa_env == "mock":
            missing.append("MPESA_ENV must be 'production' or 'sandbox'")
    if s.mpesa_env in ("sandbox", "production"):
        for name in ("mpesa_consumer_key", "mpesa_consumer_secret", "mpesa_passkey"):
            if not getattr(s, name):
                missing.append(name.upper())
    if missing:
        raise RuntimeError("Invalid API configuration: " + ", ".join(missing))
    # Development conveniences: deterministic-per-process secrets so the app always boots.
    if not s.signing_secret:
        object.__setattr__(s, "signing_secret", "dev-only-signing-secret-change-me-0123456789")
    if not s.mpesa_callback_token:
        object.__setattr__(s, "mpesa_callback_token", secrets.token_urlsafe(24))
    return s


settings = load_settings()
