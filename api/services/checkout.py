"""Unified checkout: signed quotes, order creation, stock reservations, payments and fraud checkpoints.

Order lifecycle
  quote (signed, 15 min) -> awaiting_payment (stock reserved) -> paid (stock sold)
                                   |-> held_for_review (fraud gate)  -> approve / reject
                                   |-> cancelled (reservation expired / rejected)
Stock moves only through inventory_movements (reservation, reservation_release, sale) so every change
emits a pg NOTIFY that powers the live countdown stream.
"""
from __future__ import annotations

import json
import logging
import math
from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from ..errors import ApiError, not_found
from ..registry import ModelRegistry
from ..schemas import CheckoutRequest, QuoteRequest
from ..settings import settings
from . import whatsapp
from .common import ClientMeta, check_order_token, log_prediction, order_token, sign_payload, stock_message, verify_payload
from .engagement import lock_flash_caps
from .delivery import branches_by_distance, get_sub_county, quote_delivery
from .fraud import score_order
from .mpesa import MpesaClient, MpesaError, callback_url, parse_c2b, parse_stk_callback
from .pricing import price_items

log = logging.getLogger("marion.checkout")
FINAL_PAYMENT_STATES = ("success", "failed", "cancelled", "timeout", "reversed")
STATUS_MESSAGES = {
    "pending": "Order received",
    "awaiting_payment": "Waiting for your M-Pesa payment",
    "paid": "Payment received - we are preparing your order",
    "processing": "Your order is being packed",
    "dispatched": "Your order is on the way",
    "delivered": "Delivered - thank you for choosing Marion",
    "held_for_review": "We are verifying this order and will call you shortly",
    "cancelled": "This order was cancelled",
    "refunded": "This order was refunded",
}


# ----------------------------------------------------------------------------- stock helpers
async def _availability(conn: AsyncConnection, product_ids: list[str], lock_branch: int | None = None
                        ) -> dict[tuple[int, str], int]:
    if lock_branch is None:
        cur = await conn.execute("""
            SELECT branch_id, product_id::text AS product_id, quantity_on_hand - quantity_reserved AS available
            FROM inventory WHERE product_id = ANY(%s::uuid[])""", (product_ids,))
    else:
        cur = await conn.execute("""
            SELECT branch_id, product_id::text AS product_id, quantity_on_hand - quantity_reserved AS available
            FROM inventory WHERE branch_id = %s AND product_id = ANY(%s::uuid[])
            ORDER BY product_id FOR UPDATE""", (lock_branch, product_ids))
    return {(r["branch_id"], r["product_id"]): r["available"] for r in await cur.fetchall()}


def _shortages(stock: dict[tuple[int, str], int], branch_id: int, wanted: dict[str, int]) -> list[dict[str, Any]]:
    return [{"product_id": pid, "requested": qty, "available": max(stock.get((branch_id, pid), 0), 0)}
            for pid, qty in wanted.items() if stock.get((branch_id, pid), 0) < qty]


async def _order_lines(conn: AsyncConnection, order_id: str) -> list[dict[str, Any]]:
    cur = await conn.execute("""
        SELECT product_id::text AS product_id, quantity FROM order_items WHERE order_id = %s ORDER BY line_no""",
                             (order_id,))
    return await cur.fetchall()


async def _outstanding_reservations(conn: AsyncConnection, order: dict[str, Any]) -> dict[str, int]:
    cur = await conn.execute("""
        SELECT product_id::text AS product_id, sum(delta_reserved)::int AS outstanding
        FROM inventory_movements WHERE reference = %s AND branch_id = %s
        GROUP BY product_id HAVING sum(delta_reserved) > 0""",
                             (order["order_number"], order["fulfillment_branch_id"]))
    return {r["product_id"]: r["outstanding"] for r in await cur.fetchall()}


async def reserve_stock(conn: AsyncConnection, order: dict[str, Any]) -> list[dict[str, Any]]:
    """Reserve any not-yet-reserved quantity for the order. Returns shortages (empty list = success)."""
    lines = await _order_lines(conn, order["id"])
    held = await _outstanding_reservations(conn, order)
    needed = {l["product_id"]: l["quantity"] - held.get(l["product_id"], 0) for l in lines}
    needed = {k: v for k, v in needed.items() if v > 0}
    if not needed:
        return []
    stock = await _availability(conn, list(needed), lock_branch=order["fulfillment_branch_id"])
    shortages = _shortages(stock, order["fulfillment_branch_id"], needed)
    if shortages:
        return shortages
    async with conn.cursor() as cur:
        await cur.executemany("""
            INSERT INTO inventory_movements (branch_id, product_id, delta_reserved, reason, reference)
            VALUES (%s, %s, %s, 'reservation', %s)""",
                              [(order["fulfillment_branch_id"], pid, qty, order["order_number"])
                               for pid, qty in needed.items()])
    return []


async def release_stock(conn: AsyncConnection, order: dict[str, Any]) -> None:
    held = await _outstanding_reservations(conn, order)
    async with conn.cursor() as cur:
        await cur.executemany("""
            INSERT INTO inventory_movements (branch_id, product_id, delta_reserved, reason, reference)
            VALUES (%s, %s, %s, 'reservation_release', %s)""",
                              [(order["fulfillment_branch_id"], pid, -qty, order["order_number"])
                               for pid, qty in held.items()])


async def commit_sale(conn: AsyncConnection, order: dict[str, Any]) -> None:
    """Convert the order's reservation into a sale (stock leaves the shelf)."""
    shortages = await reserve_stock(conn, order)          # no-op when fully reserved
    if shortages:
        raise ApiError(409, "insufficient_stock", "Not enough stock to fulfil this order", shortages)
    lines = await _order_lines(conn, order["id"])
    async with conn.cursor() as cur:
        await cur.executemany("""
            INSERT INTO inventory_movements (branch_id, product_id, delta_on_hand, delta_reserved, reason, reference)
            VALUES (%s, %s, %s, %s, 'sale', %s)""",
                              [(order["fulfillment_branch_id"], l["product_id"], -l["quantity"], -l["quantity"],
                                order["order_number"]) for l in lines])


async def _lock_order(conn: AsyncConnection, order_id: str) -> dict[str, Any]:
    cur = await conn.execute("""
        SELECT id::text AS id, order_number, status::text AS status, total_kes::float8 AS total_kes,
               fulfillment_branch_id, reservation_expires_at
        FROM orders WHERE id = %s FOR UPDATE""", (order_id,))
    order = await cur.fetchone()
    if order is None:
        raise not_found("Order")
    return order


# ----------------------------------------------------------------------------- quotes
async def _customer_kind(conn: AsyncConnection, phone: str | None) -> str:
    if not phone:
        return "retail"
    cur = await conn.execute("SELECT kind::text AS kind FROM customers WHERE phone_e164 = %s", (phone,))
    row = await cur.fetchone()
    return row["kind"] if row else "retail"


async def build_quote(conn: AsyncConnection, registry: ModelRegistry, req: QuoteRequest) -> dict[str, Any]:
    wanted = {str(i.product_id): i.quantity for i in req.items}
    stock = await _availability(conn, list(wanted))
    f = req.fulfilment

    if f.type == "pickup":
        cur = await conn.execute("SELECT * FROM branches WHERE id = %s AND is_active", (f.branch_id,))
        branch = await cur.fetchone()
        if branch is None:
            raise not_found("Branch")
        shortages = _shortages(stock, branch["id"], wanted)
        if shortages:
            cur = await conn.execute("SELECT id, name FROM branches WHERE is_active ORDER BY id")
            alternatives = [b for b in await cur.fetchall() if not _shortages(stock, b["id"], wanted)]
            raise ApiError(409, "insufficient_stock", f"Not enough stock at {branch['name']}",
                           {"shortages": shortages, "branches_with_stock": alternatives})
        dest = None
    else:
        sc = await get_sub_county(conn, f.sub_county_id)
        dest = {"lat": f.lat if f.lat is not None else sc["centroid_lat"],
                "lng": f.lng if f.lng is not None else sc["centroid_lng"]}
        candidates = await branches_by_distance(conn, dest["lat"], dest["lng"])
        branch = next((b for b in candidates if not _shortages(stock, b["id"], wanted)), None)
        if branch is None:
            raise ApiError(409, "insufficient_stock", "No branch can fulfil the whole cart right now",
                           {"nearest_branch": candidates[0]["name"],
                            "shortages": _shortages(stock, candidates[0]["id"], wanted)})

    kind = await _customer_kind(conn, req.customer_phone)
    _, lines = await price_items(conn, registry, list(wanted.items()), branch["id"], kind, req.channel)
    for line in lines:
        line["stock_message"] = stock_message(line["available_at_branch"], line["reorder_level"], branch["name"])

    delivery = None
    if f.type == "delivery":
        delivery = await quote_delivery(conn, registry, f.sub_county_id, dest["lat"], dest["lng"], lines, branch)
    subtotal = round(sum(l["line_total_kes"] for l in lines), 2)
    fee = delivery["fee_kes"] if delivery else 0.0
    fulfilment = {"type": f.type, "branch_id": branch["id"], "sub_county_id": f.sub_county_id,
                  "address_line": f.address_line, "landmark": f.landmark, "lat": f.lat, "lng": f.lng}
    payload = {
        "v": 1, "branch_id": branch["id"], "channel": req.channel, "fulfilment": fulfilment,
        "lines": [{"p": l["product_id"], "q": l["quantity"], "u": l["unit_price_kes"], "b": l["base_price_kes"],
                   "m": l["pricing_model_id"], "f": l["flash_sale_id"]} for l in lines],
        "delivery": None if delivery is None else {
            k: delivery[k] for k in ("fee_kes", "estimated_cost_kes", "distance_km", "vehicle_class",
                                     "delivery_model_id", "eta_hours", "package_volume_l")},
        "subtotal": subtotal, "total": round(subtotal + fee, 2),
    }
    token, expires = sign_payload("quote", payload, settings.quote_ttl_minutes * 60)
    if delivery:
        delivery = {k: v for k, v in delivery.items() if not k.startswith("_")}
    return {"quote_token": token, "expires_at": expires, "branch_id": branch["id"], "branch_name": branch["name"],
            "fulfilment": fulfilment, "lines": lines, "subtotal_kes": subtotal, "delivery": delivery,
            "delivery_fee_kes": fee, "total_kes": payload["total"]}


# ----------------------------------------------------------------------------- orders
UPSERT_CUSTOMER = """
INSERT INTO customers (phone_e164, full_name, email, default_sub_county_id)
VALUES (%(phone)s, %(name)s,
        CASE WHEN %(email)s::text IS NOT NULL AND NOT EXISTS (
                 SELECT 1 FROM customers WHERE email = %(email)s::citext AND phone_e164 <> %(phone)s)
             THEN %(email)s::citext END,
        %(sc)s)
ON CONFLICT (phone_e164) DO UPDATE
   SET full_name = EXCLUDED.full_name,
       email = coalesce(customers.email, EXCLUDED.email),
       default_sub_county_id = coalesce(customers.default_sub_county_id, EXCLUDED.default_sub_county_id)
RETURNING id::text AS id
"""


async def create_order(conn: AsyncConnection, registry: ModelRegistry, mpesa: MpesaClient, req: CheckoutRequest,
                       meta: ClientMeta) -> dict[str, Any]:
    quote = verify_payload("quote", req.quote_token)
    f = quote["fulfilment"]
    branch_id = quote["branch_id"]
    wanted = {l["p"]: l["q"] for l in quote["lines"]}
    payer = req.payer_phone or req.customer.phone
    is_whatsapp = req.payment_method == "whatsapp"
    minutes = settings.reservation_minutes_whatsapp if is_whatsapp else settings.reservation_minutes_mpesa

    async with conn.transaction():
        cur = await conn.execute(UPSERT_CUSTOMER, {"phone": req.customer.phone, "name": req.customer.full_name,
                                                   "email": req.customer.email, "sc": f["sub_county_id"]})
        customer_id = (await cur.fetchone())["id"]

        stock = await _availability(conn, list(wanted), lock_branch=branch_id)
        shortages = _shortages(stock, branch_id, wanted)
        if shortages:
            raise ApiError(409, "insufficient_stock", "Some items sold out while you were checking out",
                           {"shortages": shortages})
        await lock_flash_caps(conn, quote["lines"])

        cur = await conn.execute("""
            SELECT id::text AS id, weight_kg::float8 AS w, volume_cm3::float8 AS v
            FROM products WHERE id = ANY(%s::uuid[])""", (list(wanted),))
        dims = {r["id"]: r for r in await cur.fetchall()}
        weight = sum(dims[p]["w"] * q for p, q in wanted.items())
        volume = sum(dims[p]["v"] * q for p, q in wanted.items())

        address_id = None
