"""'Finalize via WhatsApp': a wa.me deep link carrying the fully priced order, addressed to the branch."""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

from psycopg import AsyncConnection

from ..settings import settings


def kes(amount: float) -> str:
    return f"KES {amount:,.0f}"


def wa_link(phone_e164: str, text: str) -> str:
    return f"https://wa.me/{phone_e164.lstrip('+')}?text={quote(text, safe='')}"


async def attach_order_message(conn: AsyncConnection, order_id: str) -> str:
    """Compose the order message, store it on orders.whatsapp_payload and return the wa.me URL."""
    cur = await conn.execute("""
        SELECT o.order_number, o.subtotal_kes::float8 AS subtotal, o.delivery_fee_kes::float8 AS fee,
               o.total_kes::float8 AS total, o.reservation_expires_at, b.name AS branch, b.whatsapp_e164,
               c.full_name, c.phone_e164, sc.name AS area, ca.address_line, ca.landmark, d.vehicle_class
        FROM orders o
        JOIN branches b  ON b.id = o.fulfillment_branch_id
        JOIN customers c ON c.id = o.customer_id
        LEFT JOIN sub_counties sc       ON sc.id = o.delivery_sub_county_id
        LEFT JOIN customer_addresses ca ON ca.id = o.delivery_address_id
        LEFT JOIN deliveries d          ON d.order_id = o.id
        WHERE o.id = %s""", (order_id,))
    o = await cur.fetchone()
    cur = await conn.execute("""
        SELECT p.sku, p.name, oi.quantity, oi.unit_price_kes::float8 AS unit, oi.line_total_kes::float8 AS total
        FROM order_items oi JOIN products p ON p.id = oi.product_id WHERE oi.order_id = %s ORDER BY oi.line_no""",
                             (order_id,))
    lines = await cur.fetchall()

    text = [f"Hello Marion Plumbing ({o['branch']}), I'd like to finalise order *{o['order_number']}*:", ""]
    text += [f"- {l['quantity']} x {l['name']} ({l['sku']}) @ {kes(l['unit'])} = {kes(l['total'])}" for l in lines]
    text += ["", f"Subtotal: {kes(o['subtotal'])}"]
    if o["area"]:
        where = ", ".join(x for x in (o["address_line"], o["landmark"], o["area"]) if x)
        text.append(f"Delivery to {where} ({o['vehicle_class']}): {kes(o['fee'])}")
    else:
        text.append(f"Pickup at {o['branch']}")
    text += [f"*Total: {kes(o['total'])}*", "",
             f"I will pay via M-Pesa Paybill {settings.mpesa_shortcode}, account {o['order_number']}.",
             f"Name: {o['full_name']} | Phone: {o['phone_e164']}"]
    message = "\n".join(text)
    url = wa_link(o["whatsapp_e164"], message)
    payload = {"url": url, "message": message, "to": o["whatsapp_e164"],
               "lines": [{"sku": l["sku"], "qty": l["quantity"], "unit_price": l["unit"]} for l in lines],
               "delivery_fee": o["fee"], "total": o["total"]}
    await conn.execute("UPDATE orders SET whatsapp_payload = %s WHERE id = %s", (json.dumps(payload), order_id))
    return url


def lead_message(lead: dict[str, Any]) -> str:
    return (f"Hello Marion Plumbing, I submitted a service request ({lead['service_type'].replace('_', ' ')}) "
            f"ref {lead['lead_id'][:8].upper()}: {lead['description'][:300]}")
