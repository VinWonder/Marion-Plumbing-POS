"""Pydantic request/response models."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PHONE_RE = re.compile(r"^(?:\+?254|0)?([17]\d{8})$")


def normalize_phone(raw: str) -> str:
    """Accept 07xx / 01xx / 2547xx / +2547xx (spaces and dashes ignored) and return +254XXXXXXXXX."""
    digits = re.sub(r"[\s\-()]", "", raw or "")
    match = PHONE_RE.match(digits)
    if not match:
        raise ValueError("must be a valid Kenyan mobile number, e.g. 0712 345 678")
    return "+254" + match.group(1)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# ----------------------------------------------------------------------------- pricing / delivery
class CartItem(Strict):
    product_id: UUID
    quantity: int = Field(ge=1, le=10_000)


def _merge(items: list[CartItem]) -> list[CartItem]:
    merged: dict[UUID, int] = {}
    for item in items:
        merged[item.product_id] = merged.get(item.product_id, 0) + item.quantity
    return [CartItem(product_id=k, quantity=v) for k, v in merged.items()]


class PricingRequest(Strict):
    items: list[CartItem] = Field(min_length=1, max_length=100)
    branch_id: int | None = None
    customer_kind: Literal["retail", "fundi", "contractor", "corporate"] = "retail"
    channel: Literal["web", "whatsapp", "phone", "pos"] = "web"

    @field_validator("items")
    @classmethod
    def merge_items(cls, v: list[CartItem]) -> list[CartItem]:
        return _merge(v)


class PricedLine(BaseModel):
    product_id: str
    sku: str
    name: str
    quantity: int
    base_price_kes: float
    unit_price_kes: float
    line_total_kes: float
    multiplier_predicted: float | None
    multiplier_applied: float
    available_at_branch: int
    pricing_model_id: int | None
    flash_sale_id: int | None = None
    flash: dict[str, Any] | None = None                 # running flash sale that priced this line


class PricingResponse(BaseModel):
    branch_id: int
    branch_name: str
    lines: list[PricedLine]
    subtotal_kes: float
    model: dict[str, Any] | None


class Location(Strict):
    sub_county_id: int
    lat: float | None = Field(default=None, ge=-5.0, le=5.5)
    lng: float | None = Field(default=None, ge=33.5, le=42.5)


class DeliveryQuoteRequest(Location):
    items: list[CartItem] = Field(min_length=1, max_length=100)
    branch_id: int | None = None


class DeliveryQuote(BaseModel):
    origin_branch_id: int
    origin_branch_name: str
    destination_sub_county_id: int
    destination_name: str
    distance_km: float
    package_weight_kg: float
    package_volume_l: float
    vehicle_class: str
    estimated_cost_kes: float
    fee_kes: float
    eta_hours: float
    eta_text: str
    delivery_model_id: int | None


# ----------------------------------------------------------------------------- checkout
class Fulfilment(Strict):
    type: Literal["delivery", "pickup"]
    branch_id: int | None = None                    # required for pickup
    sub_county_id: int | None = None                # required for delivery
    address_line: str | None = Field(default=None, max_length=200)
    landmark: str | None = Field(default=None, max_length=120)
    lat: float | None = Field(default=None, ge=-5.0, le=5.5)
    lng: float | None = Field(default=None, ge=33.5, le=42.5)

    @model_validator(mode="after")
    def _check(self) -> "Fulfilment":
        if self.type == "pickup" and self.branch_id is None:
            raise ValueError("branch_id is required for pickup")
        if self.type == "delivery":
            if self.sub_county_id is None:
                raise ValueError("sub_county_id is required for delivery")
            if not self.address_line:
                raise ValueError("address_line is required for delivery")
        return self


class QuoteRequest(Strict):
    items: list[CartItem] = Field(min_length=1, max_length=50)
    fulfilment: Fulfilment
    customer_phone: str | None = None
    channel: Literal["web", "whatsapp"] = "web"

    @field_validator("items")
    @classmethod
    def merge_items(cls, v: list[CartItem]) -> list[CartItem]:
        return _merge(v)

    @field_validator("customer_phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return normalize_phone(v) if v else None


class QuoteLine(PricedLine):
    stock_message: str


class QuoteResponse(BaseModel):
    quote_token: str
    expires_at: datetime
    branch_id: int
    branch_name: str
    fulfilment: dict[str, Any]
    lines: list[QuoteLine]
    subtotal_kes: float
    delivery: DeliveryQuote | None
    delivery_fee_kes: float
    total_kes: float


class Customer(Strict):
    phone: str
    full_name: str = Field(min_length=2, max_length=120)
    email: str | None = Field(default=None, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: str) -> str:
        return normalize_phone(v)


class CheckoutRequest(Strict):
    quote_token: str = Field(min_length=20, max_length=8000)
    customer: Customer
    payment_method: Literal["mpesa_stk", "whatsapp"]
    payer_phone: str | None = None                  # defaults to customer.phone
    device_fingerprint: str | None = Field(default=None, max_length=128)

    @field_validator("payer_phone")
    @classmethod
    def _payer(cls, v: str | None) -> str | None:
        return normalize_phone(v) if v else None


class PaymentInfo(BaseModel):
    method: str
    status: str
    amount_kes: float
    checkout_request_id: str | None = None
    customer_message: str | None = None
    error: str | None = None
    paybill: str | None = None
    account_reference: str | None = None


class CheckoutResponse(BaseModel):
    order_id: str
    order_number: str
    order_token: str
    status: str
    status_message: str
    total_kes: float
    reservation_expires_at: datetime | None
    payment: PaymentInfo | None
    whatsapp_url: str | None
    status_url: str


class PayRequest(Strict):
    order_token: str
    payer_phone: str | None = None

    @field_validator("payer_phone")
    @classmethod
    def _payer(cls, v: str | None) -> str | None:
        return normalize_phone(v) if v else None


# ----------------------------------------------------------------------------- leads / events / admin
class LeadRequest(Strict):
    contact_name: str = Field(min_length=2, max_length=120)
    contact_phone: str
    sub_county_id: int
    service_type: Literal["emergency_leak", "new_installation", "bathroom_renovation", "borehole_pump",
                          "water_tank", "drainage_unblock", "bulk_supply", "maintenance_contract"]
    description: str = Field(min_length=5, max_length=2000)
    estimated_budget_kes: float | None = Field(default=None, ge=0, le=1_000_000_000)
    attachments_count: int = Field(default=0, ge=0, le=20)
    channel: Literal["web", "whatsapp", "phone"] = "web"

    @field_validator("contact_phone")
    @classmethod
    def check_phone(cls, v: str) -> str:
        return normalize_phone(v)


class LeadResponse(BaseModel):
    lead_id: str
    predicted_priority: str | None
    priority_probabilities: dict[str, float] | None
    response_sla: str
    whatsapp_url: str
    scoring_model_id: int | None


CLIENT_EVENT_KINDS = ("page_view", "product_view", "search", "add_to_cart", "remove_from_cart", "checkout_start",
                      "whatsapp_export", "stock_alert_view")


class ClientEvent(Strict):
    kind: Literal["page_view", "product_view", "search", "add_to_cart", "remove_from_cart", "checkout_start",
                  "whatsapp_export", "stock_alert_view"]
    product_id: UUID | None = None
    search_query: str | None = Field(default=None, max_length=120)
    properties: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime | None = None


class EventBatch(Strict):
    session_id: UUID
    customer_phone: str | None = None
    events: list[ClientEvent] = Field(min_length=1, max_length=50)

    @field_validator("customer_phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return normalize_phone(v) if v else None


class ReviewDecision(Strict):
    decision: Literal["approve", "reject"]
    notes: str | None = Field(default=None, max_length=500)


# ----------------------------------------------------------------------------- customer accounts
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class _PhoneField(Strict):
    phone: str

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: str) -> str:
        return normalize_phone(v)


class RegisterRequest(_PhoneField):
    full_name: str = Field(min_length=2, max_length=120)
    password: str = Field(min_length=8, max_length=128)
    email: str | None = Field(default=None, max_length=254, pattern=EMAIL_PATTERN)
    # Proof for a number that already has guest orders: one of its order numbers.
    claim_order_number: str | None = Field(default=None, max_length=20)
    marketing_opt_in: bool = False


class LoginRequest(_PhoneField):
    password: str = Field(min_length=1, max_length=128)


class ProfileUpdate(Strict):
    full_name: str = Field(min_length=2, max_length=120)
    email: str | None = Field(default=None, max_length=254, pattern=EMAIL_PATTERN)
    default_sub_county_id: int | None = None
    marketing_opt_in: bool = False


class PasswordChange(Strict):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


# ----------------------------------------------------------------------------- reviews + stock alerts
class ReviewRequest(Strict):
    rating: int = Field(ge=1, le=5)
    title: str | None = Field(default=None, max_length=80)
    body: str | None = Field(default=None, max_length=1500)


class StockAlertRequest(_PhoneField):
    branch_id: int | None = None
