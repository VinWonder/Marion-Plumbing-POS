"""Django settings for the Marion back office.

The back office shares the shop's PostgreSQL database. Shop tables (products, orders, ...) stay owned by
database/schema.sql and are mapped as unmanaged models; Django's own tables (staff users, permissions,
sessions, the admin change log) live in a separate `backoffice` schema.
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

BASE_DIR = Path(__file__).resolve().parent.parent          # backoffice/
PROJECT_ROOT = BASE_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ml.config import settings as shop_settings  # noqa: E402  (also loads .env)

_db = urlsplit(shop_settings.database_url.replace("postgresql+psycopg://", "postgresql://", 1))
SHOP_SCHEMA = shop_settings.db_schema
BACKOFFICE_SCHEMA = "backoffice"

APP_ENV = os.getenv("APP_ENV", "development").strip()
DEBUG = APP_ENV not in ("production", "test") and os.getenv("BACKOFFICE_DEBUG", "true").lower() in ("1", "true", "yes")
# Production must set BACKOFFICE_SECRET_KEY. In development a stable key is derived locally.
SECRET_KEY = os.getenv("BACKOFFICE_SECRET_KEY") or (
    "dev-" + hashlib.sha256(("marion-backoffice|" + shop_settings.database_url).encode()).hexdigest())
if APP_ENV == "production" and not os.getenv("BACKOFFICE_SECRET_KEY"):
    raise RuntimeError("Set BACKOFFICE_SECRET_KEY for the back office in production")

ALLOWED_HOSTS = [h.strip() for h in os.getenv("BACKOFFICE_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",") if h.strip()]
CSRF_TRUSTED_ORIGINS = [o.strip() for o in os.getenv(
    "BACKOFFICE_TRUSTED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000,http://127.0.0.1:8001,http://localhost:8001"
).split(",") if o.strip()]

# Where the storefront is served (product photos and "view in shop" links).
STOREFRONT_URL = os.getenv("STOREFRONT_URL", "http://127.0.0.1:8000/").rstrip("/") + "/"

INSTALLED_APPS = [
    "shop.apps.MarionAdminConfig",          # django.contrib.admin with the Marion admin site
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "shop",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "backoffice_site.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
ASGI_APPLICATION = "backoffice_site.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(_db.path.lstrip("/")),
        "USER": unquote(_db.username or ""),
        "PASSWORD": unquote(_db.password or ""),
        "HOST": _db.hostname or "localhost",
        "PORT": str(_db.port or 5432),
        "CONN_MAX_AGE": 60,
        "OPTIONS": {"options": f"-c search_path={BACKOFFICE_SCHEMA},{SHOP_SCHEMA},public -c timezone=UTC"},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Africa/Nairobi"
USE_I18N = True
USE_TZ = True

# Relative, so Django prefixes it with /backoffice/ when mounted inside the API.
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# Own cookie names and paths so they never clash with the storefront.
SESSION_COOKIE_NAME = "marion_backoffice_session"
CSRF_COOKIE_NAME = "marion_backoffice_csrf"
SESSION_COOKIE_AGE = 60 * 60 * 10                 # one working day
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = APP_ENV == "production"
DATA_UPLOAD_MAX_NUMBER_FIELDS = 5000
FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
