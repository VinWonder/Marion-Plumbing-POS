"""FastAPI dependencies."""
from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Depends, Header, Request
from psycopg import AsyncConnection

from .db import get_conn
from .errors import ApiError
from .registry import ModelRegistry
from .services.mpesa import MpesaClient
from .settings import settings

Conn = Annotated[AsyncConnection, Depends(get_conn)]


def get_registry(request: Request) -> ModelRegistry:
    return request.app.state.registry


def get_mpesa(request: Request) -> MpesaClient:
    return request.app.state.mpesa


Registry = Annotated[ModelRegistry, Depends(get_registry)]
Mpesa = Annotated[MpesaClient, Depends(get_mpesa)]


def require_admin(x_admin_key: Annotated[str | None, Header()] = None) -> None:
    if not settings.admin_api_key:
        raise ApiError(503, "admin_disabled", "Set ADMIN_API_KEY to enable admin endpoints")
    if not x_admin_key or not hmac.compare_digest(x_admin_key, settings.admin_api_key):
        raise ApiError(401, "unauthorized", "Missing or invalid X-Admin-Key")
