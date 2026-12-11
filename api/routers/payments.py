"""M-Pesa webhooks (STK callback, C2B validation/confirmation) and the mock-mode simulators."""
from __future__ import annotations

import hmac
import secrets
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from ..deps import Conn, Registry
from ..errors import ApiError
from ..schemas import normalize_phone
from ..services import checkout
from ..services.common import client_meta
from ..services.mpesa import build_stk_callback
from ..settings import settings

router = APIRouter(prefix="/api/payments", tags=["payments"])
ACCEPTED = {"ResultCode": 0, "ResultDesc": "Accepted"}


def _authorise(request: Request, token: str) -> str | None:
    if not hmac.compare_digest(token, settings.mpesa_callback_token):
        raise ApiError(403, "forbidden", "Invalid callback token")
    ip = client_meta(request).ip
    if settings.mpesa_ip_allowlist and ip not in settings.mpesa_ip_allowlist:
        raise ApiError(403, "forbidden", "Callback source not allowed")
    return ip


async def _json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


@router.post("/hooks/stk/{token}", summary="Daraja STK Push result callback")
async def stk_callback(token: str, request: Request, conn: Conn, registry: Registry):
    ip = _authorise(request, token)
    await checkout.handle_stk_callback(conn, registry, await _json(request), ip)
    return ACCEPTED


@router.post("/hooks/c2b-validation/{token}", summary="Daraja C2B validation (Paybill account = order number)")
async def c2b_validation(token: str, request: Request, conn: Conn):
    _authorise(request, token)
    return await checkout.validate_c2b(conn, await _json(request))


@router.post("/hooks/c2b-confirmation/{token}", summary="Daraja C2B confirmation (WhatsApp orders paid via Paybill)")
async def c2b_confirmation(token: str, request: Request, conn: Conn, registry: Registry):
    ip = _authorise(request, token)
    await checkout.handle_c2b_confirmation(conn, registry, await _json(request), ip)
    return ACCEPTED


# ----------------------------------------------------------------------------- mock-mode simulators
def _mock_only() -> None:
    if settings.mpesa_env != "mock":
        raise ApiError(404, "not_found", "Simulators are only available when MPESA_ENV=mock")


@router.post("/simulate/stk/{checkout_request_id}", summary="[mock] Deliver an STK callback for a pending payment")
async def simulate_stk(checkout_request_id: str, conn: Conn, registry: Registry,
                       result_code: int = Query(0, description="0 success, 1032 cancelled, 1037 timeout, 1 failed")):
    _mock_only()
    cur = await conn.execute("""
        SELECT merchant_request_id, amount_kes::float8 AS amount, payer_phone_e164 AS phone
        FROM payments WHERE checkout_request_id = %s""", (checkout_request_id,))
    payment = await cur.fetchone()
    if payment is None:
        raise ApiError(404, "not_found", "Unknown checkout_request_id")
    payload = build_stk_callback(checkout_request_id, payment["merchant_request_id"], result_code, payment["amount"],
                                 payment["phone"], "S" + secrets.token_hex(5).upper()[:9] if result_code == 0 else None)
    return await checkout.handle_stk_callback(conn, registry, payload, None)


class C2BSimulation(BaseModel):
    order_number: str
    amount_kes: float = Field(gt=0)
    phone: str = "0712345678"


@router.post("/simulate/c2b", summary="[mock] Simulate a Paybill payment (validation + confirmation)")
async def simulate_c2b(body: C2BSimulation, conn: Conn, registry: Registry):
    _mock_only()
    payload = {"TransactionType": "Pay Bill", "TransID": "T" + secrets.token_hex(5).upper()[:9],
               "TransTime": "20261112120000", "TransAmount": f"{body.amount_kes:.2f}",
               "BusinessShortCode": settings.mpesa_shortcode, "BillRefNumber": body.order_number,
               "MSISDN": normalize_phone(body.phone).lstrip("+"), "FirstName": "Test"}
    validation = await checkout.validate_c2b(conn, payload)
    if validation["ResultCode"] != "0":
        return {"validation": validation}
    return {"validation": validation, "confirmation": await checkout.handle_c2b_confirmation(conn, registry, payload,
                                                                                            None)}
