"""Safaricom Daraja (M-Pesa) integration: OAuth, STK Push (Lipa Na M-Pesa Online), query, callback parsing.

MPESA_ENV=mock runs the whole flow locally: STK pushes return fabricated request IDs and the
/api/mpesa/simulate/* endpoints deliver callbacks in Daraja's exact payload shape.
"""
from __future__ import annotations

import asyncio
import base64
import secrets
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import httpx

from ..settings import ApiSettings
from .common import EAT


class MpesaError(Exception):
    pass


@dataclass(frozen=True)
class StkPushResult:
    merchant_request_id: str
    checkout_request_id: str
    customer_message: str


@dataclass(frozen=True)
class StkCallback:
    merchant_request_id: str
    checkout_request_id: str
    result_code: int
    result_desc: str
    amount: float | None
    receipt: str | None
    phone: str | None
    transaction_time: datetime | None


@dataclass(frozen=True)
class C2BConfirmation:
    trans_id: str
    amount: float
    bill_ref: str
    phone: str | None
    trans_time: datetime | None
    first_name: str | None


def msisdn(phone_e164: str) -> str:
    return phone_e164.lstrip("+")


def to_e164(value: Any) -> str | None:
    digits = str(value or "").strip().lstrip("+")
    if len(digits) == 12 and digits.startswith("254") and digits[3] in "17" and digits.isdigit():
        return "+" + digits
    return None       # newer Daraja versions mask/hash MSISDNs in some callbacks


def daraja_timestamp(now: datetime | None = None) -> str:
    return (now or datetime.now(EAT)).strftime("%Y%m%d%H%M%S")


def stk_password(shortcode: str, passkey: str, timestamp: str) -> str:
    return base64.b64encode(f"{shortcode}{passkey}{timestamp}".encode()).decode()


def _parse_time(value: Any) -> datetime | None:
    try:
        return datetime.strptime(str(int(value)), "%Y%m%d%H%M%S").replace(tzinfo=EAT)
    except (TypeError, ValueError):
        return None


def parse_stk_callback(payload: dict[str, Any]) -> StkCallback:
    try:
        cb = payload["Body"]["stkCallback"]
        items = {i.get("Name"): i.get("Value") for i in (cb.get("CallbackMetadata") or {}).get("Item", [])}
        return StkCallback(
            merchant_request_id=str(cb["MerchantRequestID"]), checkout_request_id=str(cb["CheckoutRequestID"]),
            result_code=int(cb["ResultCode"]), result_desc=str(cb.get("ResultDesc", "")),
            amount=float(items["Amount"]) if items.get("Amount") is not None else None,
            receipt=str(items["MpesaReceiptNumber"]) if items.get("MpesaReceiptNumber") else None,
            phone=to_e164(items.get("PhoneNumber")), transaction_time=_parse_time(items.get("TransactionDate")))
    except (KeyError, TypeError, ValueError) as exc:
        raise MpesaError(f"Malformed STK callback: {exc!r}") from exc


def parse_c2b(payload: dict[str, Any]) -> C2BConfirmation:
    try:
        return C2BConfirmation(trans_id=str(payload["TransID"]), amount=float(payload["TransAmount"]),
                               bill_ref=str(payload.get("BillRefNumber", "")).strip().upper(),
                               phone=to_e164(payload.get("MSISDN")), trans_time=_parse_time(payload.get("TransTime")),
                               first_name=payload.get("FirstName"))
    except (KeyError, TypeError, ValueError) as exc:
        raise MpesaError(f"Malformed C2B payload: {exc!r}") from exc


def build_stk_callback(checkout_request_id: str, merchant_request_id: str, result_code: int, amount: float,
                       phone_e164: str, receipt: str | None) -> dict[str, Any]:
    """Daraja-shaped callback body (used by the mock simulator and tests)."""
    descriptions = {0: "The service request is processed successfully.", 1: "The balance is insufficient for the transaction.",
                    1032: "Request cancelled by user", 1037: "DS timeout user cannot be reached",
                    2001: "The initiator information is invalid."}
    callback: dict[str, Any] = {"MerchantRequestID": merchant_request_id, "CheckoutRequestID": checkout_request_id,
                                "ResultCode": result_code, "ResultDesc": descriptions.get(result_code, "Failed")}
    if result_code == 0:
        callback["CallbackMetadata"] = {"Item": [
            {"Name": "Amount", "Value": amount}, {"Name": "MpesaReceiptNumber", "Value": receipt},
            {"Name": "Balance"}, {"Name": "TransactionDate", "Value": int(daraja_timestamp())},
            {"Name": "PhoneNumber", "Value": int(msisdn(phone_e164))}]}
    return {"Body": {"stkCallback": callback}}


class MpesaClient(Protocol):
    async def stk_push(self, phone_e164: str, amount: int, account_reference: str, description: str,
                       callback_url: str) -> StkPushResult: ...

    async def stk_query(self, checkout_request_id: str) -> dict[str, Any]: ...

    async def aclose(self) -> None: ...


class DarajaClient:
    def __init__(self, cfg: ApiSettings):
        self.cfg = cfg
        self.http = httpx.AsyncClient(base_url=cfg.mpesa_base_url, timeout=httpx.Timeout(20.0, connect=5.0))
        self._token: str | None = None
        self._token_expiry = 0.0
        self._lock = asyncio.Lock()

    async def _access_token(self) -> str:
        async with self._lock:
            if self._token and time.monotonic() < self._token_expiry:
                return self._token
            resp = await self.http.get("/oauth/v1/generate", params={"grant_type": "client_credentials"},
                                       auth=(self.cfg.mpesa_consumer_key, self.cfg.mpesa_consumer_secret))
            if resp.status_code != 200:
                raise MpesaError(f"Daraja OAuth failed: HTTP {resp.status_code} {resp.text[:200]}")
            data = resp.json()
            self._token = data["access_token"]
            self._token_expiry = time.monotonic() + int(data.get("expires_in", 3599)) - 60
            return self._token

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        token = await self._access_token()
        resp = await self.http.post(path, json=body, headers={"Authorization": f"Bearer {token}"})
        data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if resp.status_code != 200 or str(data.get("ResponseCode", "")) not in ("0", ""):
            message = data.get("errorMessage") or data.get("ResponseDescription") or resp.text[:200]
            raise MpesaError(f"Daraja {path} failed: HTTP {resp.status_code} {message}")
        return data

    async def stk_push(self, phone_e164: str, amount: int, account_reference: str, description: str,
                       callback_url: str) -> StkPushResult:
        ts = daraja_timestamp()
        data = await self._post("/mpesa/stkpush/v1/processrequest", {
            "BusinessShortCode": self.cfg.mpesa_shortcode,
            "Password": stk_password(self.cfg.mpesa_shortcode, self.cfg.mpesa_passkey, ts),
            "Timestamp": ts, "TransactionType": self.cfg.mpesa_transaction_type, "Amount": int(amount),
            "PartyA": msisdn(phone_e164), "PartyB": self.cfg.mpesa_shortcode, "PhoneNumber": msisdn(phone_e164),
            "CallBackURL": callback_url, "AccountReference": account_reference[:12],
            "TransactionDesc": description[:13]})
        return StkPushResult(data["MerchantRequestID"], data["CheckoutRequestID"],
                             data.get("CustomerMessage", "Check your phone to complete payment"))

    async def stk_query(self, checkout_request_id: str) -> dict[str, Any]:
        ts = daraja_timestamp()
        return await self._post("/mpesa/stkpushquery/v1/query", {
            "BusinessShortCode": self.cfg.mpesa_shortcode,
            "Password": stk_password(self.cfg.mpesa_shortcode, self.cfg.mpesa_passkey, ts),
            "Timestamp": ts, "CheckoutRequestID": checkout_request_id})

    async def aclose(self) -> None:
        await self.http.aclose()


class MockMpesaClient:
    """Offline stand-in. Phones ending in 000 simulate a Daraja rejection (e.g. invalid number)."""

    async def stk_push(self, phone_e164: str, amount: int, account_reference: str, description: str,
                       callback_url: str) -> StkPushResult:
        if phone_e164.endswith("000"):
            raise MpesaError("Daraja /mpesa/stkpush/v1/processrequest failed: HTTP 400 Invalid PhoneNumber")
        stamp = daraja_timestamp()
        return StkPushResult(f"{secrets.randbelow(90000) + 10000}-{secrets.randbelow(10**8)}-1",
                             f"ws_CO_{stamp}{secrets.token_hex(5)}", "Success. Request accepted for processing")

    async def stk_query(self, checkout_request_id: str) -> dict[str, Any]:
        return {"ResponseCode": "0", "CheckoutRequestID": checkout_request_id, "ResultCode": "4999",
                "ResultDesc": "The transaction is still under processing"}

    async def aclose(self) -> None:
        return None


def create_client(cfg: ApiSettings) -> MpesaClient:
    return MockMpesaClient() if cfg.mpesa_env == "mock" else DarajaClient(cfg)


def callback_url(cfg: ApiSettings, kind: str = "stk") -> str:
    # Daraja rejects callback URLs containing words such as "mpesa"/"safaricom", hence the neutral path.
    return f"{cfg.mpesa_callback_base_url.rstrip('/')}/api/payments/hooks/{kind}/{cfg.mpesa_callback_token}"
