"""ML inference + checkout endpoints: dynamic pricing, delivery quotes, quotes, orders, payments, leads, events."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Query, Request

from ..deps import Conn, Mpesa, Registry
from ..schemas import (CheckoutRequest, CheckoutResponse, DeliveryQuote, DeliveryQuoteRequest, EventBatch, LeadRequest,
                       LeadResponse, PayRequest, PaymentInfo, PricingRequest, PricingResponse, QuoteRequest,
                       QuoteResponse)
from ..services import checkout, leads
from ..services.common import client_meta
from ..services.delivery import quote_delivery
from ..services.pricing import price_items

router = APIRouter(prefix="/api", tags=["commerce"])


@router.post("/dynamic-pricing", response_model=PricingResponse,
             summary="Demand-, scarcity- and fuel-aware unit prices (RandomForest, with guardrails)")
async def dynamic_pricing(body: PricingRequest, conn: Conn, registry: Registry):
    branch, lines = await price_items(conn, registry, [(str(i.product_id), i.quantity) for i in body.items],
                                      body.branch_id, body.customer_kind, body.channel)
    model = registry.get("dynamic_pricing")
    return {"branch_id": branch["id"], "branch_name": branch["name"], "lines": lines,
            "subtotal_kes": round(sum(l["line_total_kes"] for l in lines), 2),
            "model": {"model_id": model.model_id, "version": model.version} if model else None}


@router.post("/delivery-quote", response_model=DeliveryQuote, summary="Predicted delivery cost, fee and ETA")
async def delivery_quote(body: DeliveryQuoteRequest, conn: Conn, registry: Registry):
    _, lines = await price_items(conn, registry, [(str(i.product_id), i.quantity) for i in body.items], body.branch_id)
    branch = None
    if body.branch_id is not None:
        cur = await conn.execute("SELECT * FROM branches WHERE id = %s AND is_active", (body.branch_id,))
        branch = await cur.fetchone()
    quote = await quote_delivery(conn, registry, body.sub_county_id, body.lat, body.lng, lines, branch)
    return {k: v for k, v in quote.items() if not k.startswith("_")}


@router.post("/checkout/quote", response_model=QuoteResponse,
             summary="Price the cart, pick the fulfilling branch, quote delivery and sign it for 15 minutes")
async def checkout_quote(body: QuoteRequest, conn: Conn, registry: Registry):
    return await checkout.build_quote(conn, registry, body)


@router.post("/checkout", response_model=CheckoutResponse, status_code=201,
             summary="Create the order from a signed quote; M-Pesa STK push or WhatsApp hand-off")
async def create_checkout(body: CheckoutRequest, request: Request, conn: Conn, registry: Registry, mpesa: Mpesa):
    return await checkout.create_order(conn, registry, mpesa, body, client_meta(request))


@router.get("/orders/{order_number}", summary="Order status for polling after the STK prompt")
async def get_order(order_number: str, conn: Conn, token: str = Query(min_length=8)):
    return await checkout.order_status(conn, order_number.upper(), token)


@router.post("/orders/{order_number}/pay", response_model=PaymentInfo, summary="Re-send the M-Pesa STK prompt")
async def pay_order(order_number: str, body: PayRequest, conn: Conn, mpesa: Mpesa):
    return await checkout.retry_payment(conn, mpesa, order_number.upper(), body.order_token, body.payer_phone)


@router.post("/leads", response_model=LeadResponse, status_code=201,
             summary="Service request intake with ML dispatch priority")
async def create_lead(body: LeadRequest, conn: Conn, registry: Registry):
    return await leads.create_lead(conn, registry, body)


@router.post("/events", status_code=202, summary="Clickstream ingestion (feeds pricing + segmentation)")
async def ingest_events(body: EventBatch, request: Request, conn: Conn):
    meta = client_meta(request)
    now = datetime.now(timezone.utc)

    def stamp(ts: datetime | None) -> datetime:
        # Trust client clocks only within the last 24h (offline queues); otherwise use server time.
        if ts is None or ts.tzinfo is None or not (now - timedelta(hours=24) <= ts <= now + timedelta(minutes=2)):
            return now
        return ts

    customer_id = None
    if body.customer_phone:
        cur = await conn.execute("SELECT id FROM customers WHERE phone_e164 = %s", (body.customer_phone,))
        row = await cur.fetchone()
        customer_id = row["id"] if row else None
    async with conn.cursor() as cur:
        async with cur.copy("""COPY user_events (session_id, customer_id, product_id, kind, search_query, ip_address,
                                                 geo_lat, geo_lng, user_agent, properties, occurred_at)
                               FROM STDIN""") as copy:
            for e in body.events:
                await copy.write_row((body.session_id, customer_id, e.product_id, e.kind, e.search_query, meta.ip,
                                      meta.geo_lat, meta.geo_lng, (meta.user_agent or "")[:300],
                                      json.dumps(e.properties)[:4000], stamp(e.occurred_at)))
    return {"accepted": len(body.events)}
