"""Small helpers shared across services: client metadata, signed tokens, stock copy, prediction logging."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Request
from psycopg import AsyncConnection

from ..errors import ApiError
from ..settings import settings

EAT = timezone(timedelta(hours=3))


# ----------------------------------------------------------------------------- client metadata
@dataclass(frozen=True)
class ClientMeta:
    ip: str | None
    geo_lat: float | None
    geo_lng: float | None
    user_agent: str | None


def _float_header(request: Request, name: str, low: float, high: float) -> float | None:
    raw = request.headers.get(name)
    try:
        value = float(raw) if raw is not None else None
    except ValueError:
        return None
    return value if value is not None and low <= value <= high else None


def client_meta(request: Request) -> ClientMeta:
    ip = request.client.host if request.client else None
    if settings.trust_proxy:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            ip = forwarded.split(",")[0].strip()
        # Geo headers are only trustworthy when set by our own edge proxy.
        lat = _float_header(request, settings.geo_lat_header, -90, 90)
        lng = _float_header(request, settings.geo_lng_header, -180, 180)
    else:
        lat = lng = None
    if ip in ("testclient", ""):
        ip = None
    return ClientMeta(ip=ip, geo_lat=lat, geo_lng=lng, user_agent=request.headers.get("user-agent"))


# ----------------------------------------------------------------------------- signed tokens
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(purpose: str, body: str) -> str:
    key = settings.signing_secret.encode()
    return _b64(hmac.new(key, f"{purpose}.{body}".encode(), hashlib.sha256).digest())


def sign_payload(purpose: str, payload: dict[str, Any], ttl_seconds: int) -> tuple[str, datetime]:
    expires = int(time.time()) + ttl_seconds
    body = _b64(json.dumps({**payload, "exp": expires}, separators=(",", ":"), sort_keys=True).encode())
    return f"{body}.{_sign(purpose, body)}", datetime.fromtimestamp(expires, tz=timezone.utc)


def verify_payload(purpose: str, token: str) -> dict[str, Any]:
    try:
        body, signature = token.split(".", 1)
    except ValueError:
        raise ApiError(400, "invalid_token", "Malformed token") from None
    if not hmac.compare_digest(signature, _sign(purpose, body)):
        raise ApiError(400, "invalid_token", "Token signature is invalid")
    payload = json.loads(_unb64(body))
    if payload.get("exp", 0) < time.time():
        raise ApiError(410, "token_expired", "This quote has expired; please refresh your cart")
    return payload


def order_token(order_id: str) -> str:
    return _sign("order", order_id)[:32]


def check_order_token(order_id: str, token: str) -> None:
    if not hmac.compare_digest(order_token(order_id), token or ""):
        raise ApiError(403, "forbidden", "Invalid order token")


# ----------------------------------------------------------------------------- copy + misc
def stock_message(available: int, reorder_level: int, branch_name: str) -> str:
    if available <= 0:
        return f"Out of stock at {branch_name}"
    if available <= reorder_level:
        return f"Only {available} left at {branch_name}"
    return f"In stock at {branch_name}"


def local_now() -> datetime:
    return datetime.now(EAT)


async def log_prediction(conn: AsyncConnection, model_id: int, entity_type: str, entity_id: str,
                         score: float | None, output: dict[str, Any]) -> None:
    await conn.execute(
        "INSERT INTO ml_predictions (model_id, entity_type, entity_id, score, output) VALUES (%s, %s, %s, %s, %s)",
        (model_id, entity_type, entity_id, score, json.dumps(output, default=str)))


async def get_branch(conn: AsyncConnection, branch_id: int | None) -> dict[str, Any]:
    if branch_id is None:
        cur = await conn.execute("SELECT * FROM branches WHERE code = %s AND is_active", (settings.default_branch_code,))
    else:
        cur = await conn.execute("SELECT * FROM branches WHERE id = %s AND is_active", (branch_id,))
    row = await cur.fetchone()
    if row is None:
        raise ApiError(404, "not_found", "Branch not found")
    return row
