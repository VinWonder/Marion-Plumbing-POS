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
        if f["type"] == "delivery":
            sc = await get_sub_county(conn, f["sub_county_id"])
            cur = await conn.execute("""
                INSERT INTO customer_addresses (customer_id, sub_county_id, label, address_line, landmark, lat, lng)
                VALUES (%s, %s, 'Delivery', %s, %s, %s, %s) RETURNING id""",
                                     (customer_id, f["sub_county_id"], f["address_line"], f["landmark"],
                                      f["lat"] if f["lat"] is not None else sc["centroid_lat"],
                                      f["lng"] if f["lng"] is not None else sc["centroid_lng"]))
            address_id = (await cur.fetchone())["id"]

        delivery = quote["delivery"]
        cur = await conn.execute("""
            INSERT INTO orders (customer_id, fulfillment_branch_id, delivery_address_id, delivery_sub_county_id,
                                channel, status, subtotal_kes, delivery_fee_kes, total_weight_kg, client_ip,
                                ip_geo_lat, ip_geo_lng, device_fingerprint, reservation_expires_at)
            VALUES (%s, %s, %s, %s, %s, 'awaiting_payment', %s, %s, %s, %s, %s, %s, %s,
                    now() + make_interval(mins => %s))
            RETURNING id::text AS id, order_number, placed_at, total_kes::float8 AS total_kes,
                      reservation_expires_at, fulfillment_branch_id""",
                                 (customer_id, branch_id, address_id, f["sub_county_id"],
                                  "whatsapp" if is_whatsapp else quote["channel"], quote["subtotal"],
                                  delivery["fee_kes"] if delivery else 0, round(weight, 3), meta.ip,
                                  meta.geo_lat, meta.geo_lng, req.device_fingerprint, minutes))
        order = await cur.fetchone()

        async with conn.cursor() as c:
            await c.executemany("""
                INSERT INTO order_items (order_id, line_no, product_id, quantity, base_price_kes, unit_price_kes,
                                         pricing_model_id, flash_sale_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                                [(order["id"], n, l["p"], l["q"], l["b"], l["u"], l["m"], l.get("f"))
                                 for n, l in enumerate(quote["lines"], start=1)])
        await reserve_stock(conn, order)

        if delivery:
            cur = await conn.execute("""
                SELECT id FROM fuel_price_index WHERE region = 'Nairobi' AND effective_from <= current_date
                ORDER BY effective_from DESC LIMIT 1""")
            fuel = await cur.fetchone()
            await conn.execute("""
                INSERT INTO deliveries (order_id, origin_branch_id, destination_sub_county_id, distance_km,
                                        package_weight_kg, package_volume_cm3, fuel_index_id, vehicle_class,
                                        quoted_fee_kes)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                               (order["id"], branch_id, f["sub_county_id"], delivery["distance_km"],
                                max(weight, 0.001), max(volume, 1), fuel["id"] if fuel else None,
                                delivery["vehicle_class"], delivery["fee_kes"]))
            if delivery.get("delivery_model_id"):
                await log_prediction(conn, delivery["delivery_model_id"], "order", order["id"],
                                     delivery["estimated_cost_kes"], {"stage": "delivery_quote", **delivery})

        fraud = await score_order(conn, registry, order["id"], "pre_payment", payer,
                                  "mpesa_c2b" if is_whatsapp else "mpesa_stk")
        status = "awaiting_payment"
        if fraud.decision == "block":
            status = "held_for_review"
            await conn.execute("""UPDATE orders SET status = 'held_for_review', status_reason = %s WHERE id = %s""",
                               (f"Pre-payment fraud gate (p={fraud.probability})", order["id"]))

    result = {"order_id": order["id"], "order_number": order["order_number"], "order_token": order_token(order["id"]),
              "status": status, "status_message": STATUS_MESSAGES[status], "total_kes": order["total_kes"],
              "reservation_expires_at": order["reservation_expires_at"], "payment": None, "whatsapp_url": None,
              "status_url": f"/api/orders/{order['order_number']}"}
    if status == "held_for_review":
        return result
    if is_whatsapp:
        result["whatsapp_url"] = await whatsapp.attach_order_message(conn, order["id"])
        result["payment"] = {"method": "mpesa_c2b", "status": "awaiting_customer", "amount_kes": order["total_kes"],
                             "paybill": settings.mpesa_shortcode, "account_reference": order["order_number"],
                             "customer_message": f"Pay via M-Pesa Paybill {settings.mpesa_shortcode}, "
                                                 f"account {order['order_number']}"}
    else:
        result["payment"] = await initiate_stk(conn, mpesa, order, payer)
    return result


async def initiate_stk(conn: AsyncConnection, mpesa: MpesaClient, order: dict[str, Any], payer: str) -> dict[str, Any]:
    amount = int(math.ceil(order["total_kes"]))
    try:
        res = await mpesa.stk_push(payer, amount, order["order_number"], "Marion Order", callback_url(settings))
    except (MpesaError, OSError) as exc:
        log.warning("STK push failed for %s: %s", order["order_number"], exc)
        await conn.execute("""
            INSERT INTO payments (order_id, method, status, amount_kes, payer_phone_e164, result_desc, completed_at)
            VALUES (%s, 'mpesa_stk', 'failed', %s, %s, %s, now())""", (order["id"], amount, payer, str(exc)[:500]))
        return {"method": "mpesa_stk", "status": "failed", "amount_kes": amount,
                "error": "We could not reach M-Pesa. Please retry, or finalise via WhatsApp."}
    await conn.execute("""
        INSERT INTO payments (order_id, method, status, amount_kes, payer_phone_e164, merchant_request_id,
                              checkout_request_id)
        VALUES (%s, 'mpesa_stk', 'pending', %s, %s, %s, %s)""",
                       (order["id"], amount, payer, res.merchant_request_id, res.checkout_request_id))
    return {"method": "mpesa_stk", "status": "pending", "amount_kes": amount,
            "checkout_request_id": res.checkout_request_id, "customer_message": res.customer_message}


async def retry_payment(conn: AsyncConnection, mpesa: MpesaClient, order_number: str, token: str,
                        payer_phone: str | None) -> dict[str, Any]:
    cur = await conn.execute("""
        SELECT o.id::text AS id, o.order_number, o.status::text AS status, o.total_kes::float8 AS total_kes,
               o.reservation_expires_at > now() AS reservation_live, c.phone_e164 AS customer_phone,
               EXISTS (SELECT 1 FROM payments p WHERE p.order_id = o.id AND p.status = 'pending'
                       AND p.initiated_at > now() - interval '60 seconds') AS stk_in_flight
        FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.order_number = %s""", (order_number,))
    order = await cur.fetchone()
    if order is None:
        raise not_found("Order")
    check_order_token(order["id"], token)
    if order["status"] != "awaiting_payment" or not order["reservation_live"]:
        raise ApiError(409, "not_payable", f"Order is {order['status']} and cannot be paid now")
    if order["stk_in_flight"]:
        raise ApiError(429, "payment_in_progress", "A payment prompt was just sent; check your phone")
    return await initiate_stk(conn, mpesa, order, payer_phone or order["customer_phone"])


async def apply_payment_success(conn: AsyncConnection, registry: ModelRegistry, order_id: str) -> str:
    """Call inside a transaction after a payment row was marked success. Returns the new order status."""
    order = await _lock_order(conn, order_id)
    if order["status"] in ("paid", "processing", "dispatched", "delivered", "refunded"):
        return order["status"]
    cur = await conn.execute("""
        SELECT coalesce(sum(amount_kes), 0)::float8 AS paid FROM payments WHERE order_id = %s AND status = 'success'""",
                             (order_id,))
    paid = (await cur.fetchone())["paid"]
    if paid + 0.5 < order["total_kes"]:
        await conn.execute("UPDATE orders SET status_reason = %s WHERE id = %s",
                           (f"Partial payment: KES {paid:,.0f} of {order['total_kes']:,.0f}", order_id))
        return order["status"]
    if order["status"] == "cancelled":                  # paid after the reservation expired
        shortages = await reserve_stock(conn, order)
        if shortages:
            await conn.execute("""
                UPDATE orders SET status = 'held_for_review', paid_at = now(),
                       status_reason = 'Paid after reservation expired and stock is no longer available' WHERE id = %s""",
                               (order_id,))
            return "held_for_review"

    fraud = await score_order(conn, registry, order_id, "post_payment")
    if order["status"] == "held_for_review" or fraud.decision != "allow":
        reason = (f"Post-payment fraud review (p={fraud.probability})" if fraud.decision != "allow"
                  else "Held before payment; awaiting manual review")
        await conn.execute("""
            UPDATE orders SET status = 'held_for_review', paid_at = coalesce(paid_at, now()), status_reason = %s
            WHERE id = %s""", (reason, order_id))
        return "held_for_review"
    await commit_sale(conn, order)
    await conn.execute("""
        UPDATE orders SET status = 'paid', paid_at = now(), reservation_expires_at = NULL, status_reason = NULL
        WHERE id = %s""", (order_id,))
    return "paid"


# ----------------------------------------------------------------------------- M-Pesa webhooks
async def handle_stk_callback(conn: AsyncConnection, registry: ModelRegistry, payload: dict[str, Any],
                              source_ip: str | None) -> dict[str, Any]:
    checkout_id = str(((payload.get("Body") or {}).get("stkCallback") or {}).get("CheckoutRequestID", "unknown"))
    cur = await conn.execute("""
        INSERT INTO mpesa_callbacks (checkout_request_id, payload, source_ip) VALUES (%s, %s, %s) RETURNING id""",
                             (checkout_id, json.dumps(payload), source_ip))
    callback_id = (await cur.fetchone())["id"]
    outcome: dict[str, Any] = {"callback_id": callback_id}
    try:
        cb = parse_stk_callback(payload)
        async with conn.transaction():
            cur = await conn.execute("""
                SELECT id::text AS id, order_id::text AS order_id, status::text AS status, amount_kes::float8 AS amount
                FROM payments WHERE checkout_request_id = %s FOR UPDATE""", (cb.checkout_request_id,))
            payment = await cur.fetchone()
            if payment is None:
                raise LookupError(f"Unknown CheckoutRequestID {cb.checkout_request_id}")
            if payment["status"] in FINAL_PAYMENT_STATES:
                outcome["duplicate"] = True
            elif cb.result_code == 0:
                if cb.amount is not None and cb.amount + 0.5 < payment["amount"]:
                    log.warning("STK amount mismatch for %s: %s < %s", cb.checkout_request_id, cb.amount,
                                payment["amount"])
                await conn.execute("""
                    UPDATE payments SET status = 'success', mpesa_receipt_number = %s, result_code = 0, result_desc = %s,
                           amount_kes = coalesce(%s, amount_kes), completed_at = coalesce(%s, now())
                    WHERE id = %s""", (cb.receipt, cb.result_desc, cb.amount, cb.transaction_time, payment["id"]))
                outcome["order_status"] = await apply_payment_success(conn, registry, payment["order_id"])
            else:
                status = {1032: "cancelled", 1037: "timeout"}.get(cb.result_code, "failed")
                await conn.execute("""
                    UPDATE payments SET status = %s, result_code = %s, result_desc = %s, completed_at = now()
                    WHERE id = %s""", (status, cb.result_code, cb.result_desc, payment["id"]))
                outcome["payment_status"] = status
        await conn.execute("UPDATE mpesa_callbacks SET processed_at = now() WHERE id = %s", (callback_id,))
    except Exception as exc:   # never 5xx to Safaricom; keep the raw payload for reconciliation
        log.exception("STK callback %s failed", callback_id)
        await conn.execute("UPDATE mpesa_callbacks SET processing_error = %s WHERE id = %s",
                           (repr(exc)[:1000], callback_id))
        outcome["error"] = repr(exc)
    return outcome


async def validate_c2b(conn: AsyncConnection, payload: dict[str, Any]) -> dict[str, str]:
    ref = str(payload.get("BillRefNumber", "")).strip().upper()
    cur = await conn.execute("""
        SELECT 1 FROM orders WHERE order_number = %s AND status IN ('awaiting_payment', 'held_for_review')""", (ref,))
    if await cur.fetchone() is None:
        return {"ResultCode": "C2B00012", "ResultDesc": "Rejected: unknown or closed order number"}
    return {"ResultCode": "0", "ResultDesc": "Accepted"}


async def handle_c2b_confirmation(conn: AsyncConnection, registry: ModelRegistry, payload: dict[str, Any],
                                  source_ip: str | None) -> dict[str, Any]:
    trans_id = str(payload.get("TransID", "unknown"))
    cur = await conn.execute("""
        INSERT INTO mpesa_callbacks (checkout_request_id, payload, source_ip) VALUES (%s, %s, %s) RETURNING id""",
                             (f"c2b:{trans_id}", json.dumps(payload), source_ip))
    callback_id = (await cur.fetchone())["id"]
    outcome: dict[str, Any] = {"callback_id": callback_id}
    try:
        c2b = parse_c2b(payload)
        async with conn.transaction():
            cur = await conn.execute("SELECT id::text AS id FROM orders WHERE order_number = %s", (c2b.bill_ref,))
            order = await cur.fetchone()
            if order is None:
                raise LookupError(f"Unmatched C2B payment {c2b.trans_id} for account '{c2b.bill_ref}'")
            cur = await conn.execute("""
                INSERT INTO payments (order_id, method, status, amount_kes, payer_phone_e164, mpesa_receipt_number,
                                      result_code, result_desc, initiated_at, completed_at)
                VALUES (%s, 'mpesa_c2b', 'success', %s, %s, %s, 0, 'C2B confirmation',
                        coalesce(%s, now()), coalesce(%s, now()))
                ON CONFLICT (mpesa_receipt_number) DO NOTHING RETURNING id""",
                                     (order["id"], c2b.amount, c2b.phone, c2b.trans_id, c2b.trans_time, c2b.trans_time))
            if await cur.fetchone() is None:
                outcome["duplicate"] = True
            else:
                outcome["order_status"] = await apply_payment_success(conn, registry, order["id"])
        await conn.execute("UPDATE mpesa_callbacks SET processed_at = now() WHERE id = %s", (callback_id,))
    except Exception as exc:
        log.exception("C2B confirmation %s failed", callback_id)
        await conn.execute("UPDATE mpesa_callbacks SET processing_error = %s WHERE id = %s",
                           (repr(exc)[:1000], callback_id))
        outcome["error"] = repr(exc)
    return outcome


# ----------------------------------------------------------------------------- order status / ops
async def order_status(conn: AsyncConnection, order_number: str, token: str) -> dict[str, Any]:
    cur = await conn.execute("""
        SELECT o.id::text AS id, o.order_number, o.status::text AS status, o.status_reason, o.channel::text AS channel,
               o.subtotal_kes::float8 AS subtotal_kes, o.delivery_fee_kes::float8 AS delivery_fee_kes,
               o.total_kes::float8 AS total_kes, o.placed_at, o.paid_at, o.reservation_expires_at,
               b.name AS branch_name, sc.name AS delivery_area, o.whatsapp_payload
        FROM orders o JOIN branches b ON b.id = o.fulfillment_branch_id
        LEFT JOIN sub_counties sc ON sc.id = o.delivery_sub_county_id
        WHERE o.order_number = %s""", (order_number,))
    order = await cur.fetchone()
    if order is None:
        raise not_found("Order")
    check_order_token(order["id"], token)
    cur = await conn.execute("""
        SELECT oi.line_no, p.sku, p.name, oi.quantity, oi.unit_price_kes::float8 AS unit_price_kes,
               oi.line_total_kes::float8 AS line_total_kes
        FROM order_items oi JOIN products p ON p.id = oi.product_id WHERE oi.order_id = %s ORDER BY oi.line_no""",
                             (order["id"],))
    items = await cur.fetchall()
    cur = await conn.execute("""
        SELECT method::text AS method, status::text AS status, amount_kes::float8 AS amount_kes,
               mpesa_receipt_number AS receipt, result_desc, initiated_at, completed_at
        FROM payments WHERE order_id = %s ORDER BY initiated_at""", (order["id"],))
    payments = await cur.fetchall()
    message = STATUS_MESSAGES.get(order["status"], order["status"])
    if order["status"] == "cancelled" and order["status_reason"]:
        message = f"{message}: {order['status_reason']}"
    whatsapp_url = (order.pop("whatsapp_payload") or {}).get("url")
    return {**{k: v for k, v in order.items() if k not in ("id", "status_reason")}, "status_message": message,
            "items": items, "payments": payments, "whatsapp_url": whatsapp_url}


async def expire_reservations(pool: AsyncConnectionPool) -> int:
    """Cancel unpaid orders whose reservation window has passed and release their stock."""
    expired = 0
    async with pool.connection() as conn:
        async with conn.transaction():
            cur = await conn.execute("""
                SELECT o.id::text AS id, o.order_number, o.fulfillment_branch_id
                FROM orders o
                WHERE o.status = 'awaiting_payment' AND o.reservation_expires_at < now()
                  AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.order_id = o.id AND p.status = 'pending'
                                  AND p.initiated_at > now() - interval '3 minutes')
                ORDER BY o.reservation_expires_at LIMIT 200
                FOR UPDATE OF o SKIP LOCKED""")
            for order in await cur.fetchall():
                await release_stock(conn, order)
                # Payment rows stay untouched: a late Daraja success must still be honoured
                # (apply_payment_success re-reserves stock or holds the order for review).
                await conn.execute("""
                    UPDATE orders SET status = 'cancelled', status_reason = 'Payment window expired' WHERE id = %s""",
                                   (order["id"],))
                expired += 1
    return expired


async def review_order(conn: AsyncConnection, order_number: str, decision: str, notes: str | None) -> dict[str, Any]:
    async with conn.transaction():
        cur = await conn.execute("SELECT id::text AS id FROM orders WHERE order_number = %s", (order_number,))
        row = await cur.fetchone()
        if row is None:
            raise not_found("Order")
        order = await _lock_order(conn, row["id"])
        if order["status"] != "held_for_review":
            raise ApiError(409, "not_in_review", f"Order is {order['status']}, not held_for_review")
        cur = await conn.execute("""
            SELECT coalesce(sum(amount_kes), 0)::float8 AS paid FROM payments WHERE order_id = %s AND status = 'success'""",
                                 (order["id"],))
        paid = (await cur.fetchone())["paid"] + 0.5 >= order["total_kes"]
        await conn.execute("""
            INSERT INTO fraud_labels (order_id, is_fraud, source, notes) VALUES (%s, %s, 'manual_review', %s)
            ON CONFLICT (order_id) DO UPDATE SET is_fraud = EXCLUDED.is_fraud, source = EXCLUDED.source,
                   notes = EXCLUDED.notes, labeled_at = now()""", (order["id"], decision == "reject", notes))
        if decision == "approve":
            if paid:
                await commit_sale(conn, order)
                status, reason = "paid", None
                await conn.execute("""UPDATE orders SET status = 'paid', reservation_expires_at = NULL,
                                      status_reason = NULL WHERE id = %s""", (order["id"],))
            else:
                shortages = await reserve_stock(conn, order)
                if shortages:
                    raise ApiError(409, "insufficient_stock", "Stock is no longer available for this order", shortages)
                status, reason = "awaiting_payment", "Approved in review; awaiting payment"
                await conn.execute("""
                    UPDATE orders SET status = 'awaiting_payment', status_reason = %s,
                           reservation_expires_at = now() + make_interval(mins => %s) WHERE id = %s""",
                                   (reason, settings.reservation_minutes_mpesa, order["id"]))
        else:
            await release_stock(conn, order)
            status = "cancelled"
            reason = "Rejected after fraud review" + (" - refund due" if paid else "")
            await conn.execute("UPDATE orders SET status = 'cancelled', status_reason = %s WHERE id = %s",
                               (reason, order["id"]))
    return {"order_number": order_number, "status": status, "status_reason": reason, "refund_due": paid and
            decision == "reject"}
