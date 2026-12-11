"""Marion Plumbing Services API (FastAPI)."""
from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from ml.config import PROJECT_ROOT

from .db import create_pool
from .errors import install_handlers
from .registry import ModelRegistry
from .routers import accounts, admin, analytics, catalog, commerce, engagement as engagement_router, payments
from .services.accounts import ensure_schema
from .services import engagement
from .services.mpesa import create_client
from .services.realtime import InventoryBroadcaster, housekeeping
from .settings import settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("marion.api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = create_pool()
    await pool.open(wait=True, timeout=30)
    registry = ModelRegistry()
    async with pool.connection() as conn:
        await ensure_schema(conn)
        await engagement.ensure_schema(conn)
        loaded = await registry.load(conn)
    log.info("models loaded: %s; unavailable: %s", loaded, registry.errors)

    broadcaster = InventoryBroadcaster()
    broadcaster.start()
    app.state.pool, app.state.registry, app.state.broadcaster = pool, registry, broadcaster
    app.state.mpesa = create_client(settings)
    jobs = asyncio.create_task(housekeeping(pool), name="housekeeping")
    try:
        yield
    finally:
        jobs.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await jobs
        await broadcaster.stop()
        await app.state.mpesa.aclose()
        await pool.close()


app = FastAPI(title="Marion Plumbing Services API", version="2.0.0", lifespan=lifespan,
              description="Catalogue, ML inference (pricing, delivery, fraud, leads, bundles, segments), "
                          "unified checkout with M-Pesa STK Push and WhatsApp hand-off.")
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=False,
                   allow_methods=["GET", "POST", "DELETE"], allow_headers=["Content-Type", "X-Admin-Key", "Authorization"])
install_handlers(app)
for module in (catalog, engagement_router, commerce, payments, accounts, admin, analytics):
    app.include_router(module.router)


@app.get("/api/health", tags=["ops"])
async def health(request: Request):
    db_ok = True
    try:
        async with request.app.state.pool.connection() as conn:
            await conn.execute("SELECT 1")
    except Exception:
        db_ok = False
    registry = request.app.state.registry
    return {"status": "ok" if db_ok else "degraded", "database": db_ok, "models": registry.versions(),
            "models_unavailable": list(registry.errors), "mpesa_mode": settings.mpesa_env,
            "paybill": settings.mpesa_shortcode,
            "realtime_listener": request.app.state.broadcaster.connected.is_set(),
            "realtime_subscribers": request.app.state.broadcaster.subscriber_count}


# Back office (Django admin for staff) at /backoffice/. Optional: the API runs without it.
class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser must re-check on each load (a cheap 304 when unchanged), so a new release
    reaches customers straight away instead of an old cached copy of the shop's scripts."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def _mount_backoffice() -> None:
    import os
    import sys

    from fastapi.responses import RedirectResponse

    backoffice_dir = PROJECT_ROOT / "backoffice"
    if not backoffice_dir.is_dir():
        return
    try:
        sys.path.insert(0, str(backoffice_dir))
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backoffice_site.settings")
        from django.core.asgi import get_asgi_application
        django_app = get_asgi_application()
    except Exception:
        log.exception("back office not mounted (run: python backoffice/manage.py init_backoffice)")
        return

    @app.get("/backoffice", include_in_schema=False)
    async def _backoffice_slash():
        return RedirectResponse("/backoffice/")

    static_dir = backoffice_dir / "staticfiles"
    if static_dir.is_dir():
        app.mount("/backoffice/static", RevalidatedStaticFiles(directory=static_dir), name="backoffice-static")
    async def backoffice_app(scope, receive, send):
        # ASGI expects lower-case header names; Django sends "Content-Length", which the gzip layer
        # then fails to replace, producing two conflicting lengths.
        async def lower_headers(message):
            if message["type"] == "http.response.start":
                message = {**message, "headers": [(k.lower(), v) for k, v in message.get("headers", [])]}
            await send(message)
        await django_app(scope, receive, lower_headers)

    app.mount("/backoffice", backoffice_app, name="backoffice")


_mount_backoffice()

# Storefront (Phase 3). Mounted last so every /api route above takes precedence.
FRONTEND_DIR = PROJECT_ROOT / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount("/", RevalidatedStaticFiles(directory=FRONTEND_DIR, html=True), name="storefront")
