"""Business rules for back-office actions.

Stock changes go through inventory_movements (the database trigger updates `inventory` and notifies the
live storefront). Order rules that already exist in the API (fraud review, customer password reset) are
called directly from api/services so the two never disagree.
"""
from __future__ import annotations

import asyncio
import sys
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import connection, transaction

# Reasons a person may record by hand, and the sign the change must have.
MANUAL_REASONS = {
    "purchase_receipt": +1, "return": +1, "transfer_in": +1,
    "transfer_out": -1, "sale": -1, "adjustment": 0,
}


def _rows(sql: str, params: tuple | list = ()) -> list[dict[str, Any]]:
    with connection.cursor() as cur:
        cur.execute(sql, params)
        if cur.description is None:
            return []
        cols = [c.name for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


# ----------------------------------------------------------------------------- stock
def ensure_inventory_rows(product_id) -> None:
    """Every active branch gets a stock row for a new product (movements need one)."""
    _rows("""INSERT INTO inventory (branch_id, product_id)
             SELECT id, %s FROM branches WHERE is_active
             ON CONFLICT (branch_id, product_id) DO NOTHING""", [product_id])


def _check_movement(row: dict[str, int] | None, delta: int, reason: str) -> None:
    if reason not in MANUAL_REASONS:
        raise ValidationError("That reason is recorded automatically by checkout.")
    sign = MANUAL_REASONS[reason]
    if delta == 0:
        raise ValidationError("Enter a quantity other than 0.")
    if sign and (delta > 0) != (sign > 0):
        raise ValidationError("For this reason the change must be "
                              + ("positive (adding stock)." if sign > 0 else "negative (removing stock), e.g. -3."))
    on_hand, reserved = (row["on_hand"], row["reserved"]) if row else (0, 0)
    if on_hand + delta < 0:
        raise ValidationError(f"Only {on_hand} on hand at this branch; you can remove at most {on_hand}.")
    if on_hand + delta < reserved:
        raise ValidationError(f"{reserved} are reserved for unpaid orders; at least that many must stay on hand.")


def _stock_row(branch_id: int, product_id, lock: bool = False) -> dict[str, int] | None:
    rows = _rows(f"""SELECT quantity_on_hand AS on_hand, quantity_reserved AS reserved FROM inventory
                     WHERE branch_id = %s AND product_id = %s {"FOR UPDATE" if lock else ""}""", [branch_id, product_id])
    return rows[0] if rows else None


def validate_movement(branch_id: int, product_id, delta: int, reason: str) -> None:
    """Form-time check (the write re-checks under a row lock)."""
    _check_movement(_stock_row(branch_id, product_id), delta, reason)


def record_movement(branch_id: int, product_id, delta: int, reason: str, reference: str | None) -> int:
    with transaction.atomic():
        _rows("""INSERT INTO inventory (branch_id, product_id) VALUES (%s, %s)
                 ON CONFLICT (branch_id, product_id) DO NOTHING""", [branch_id, product_id])
        _check_movement(_stock_row(branch_id, product_id, lock=True), delta, reason)
        return _rows("""INSERT INTO inventory_movements (branch_id, product_id, delta_on_hand, reason, reference)
                        VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                     [branch_id, product_id, delta, reason, reference or None])[0]["id"]


MAX_REORDER_LEVEL = 100_000


def _check_reorder_level(level) -> int:
    try:
        level = int(level)
    except (TypeError, ValueError):
        raise ValidationError("Enter a whole number.") from None
    if not 0 <= level <= MAX_REORDER_LEVEL:
        raise ValidationError(f"The reorder level must be between 0 and {MAX_REORDER_LEVEL:,}.")
    return level


def set_reorder_level(branch_id: int, product_id, level: int) -> None:
    set_reorder_levels([(branch_id, product_id)], level)


def set_reorder_levels(rows: list[tuple[int, Any]], level: int) -> int:
    """Set the low-stock warning level for (branch, product) pairs. Returns how many rows changed."""
    level = _check_reorder_level(level)
    changed = 0
    with transaction.atomic():
        for branch_id, product_id in rows:
            changed += len(_rows("""UPDATE inventory SET reorder_level = %s
                                    WHERE branch_id = %s AND product_id = %s AND reorder_level <> %s
                                    RETURNING 1""", [level, branch_id, product_id, level]))
    return changed


# ----------------------------------------------------------------------------- branches
def default_branch_code() -> str:
    from api.settings import settings as api_settings
    return api_settings.default_branch_code


def setup_branch_stock(branch_id: int, copy_levels_from: int | None = None) -> int:
    """Give a branch a stock row (0 on hand) for every product, so it can receive stock and take orders.

    Reorder levels are copied from another branch when one is given, otherwise the table default applies.
    Safe to run again (e.g. when a branch is reopened after products were added). Returns rows created.
    """
    if copy_levels_from:
        rows = _rows("""INSERT INTO inventory (branch_id, product_id, reorder_level)
                        SELECT %s, p.id, coalesce(src.reorder_level, 5) FROM products p
                        LEFT JOIN inventory src ON src.product_id = p.id AND src.branch_id = %s
                        ON CONFLICT (branch_id, product_id) DO NOTHING RETURNING 1""",
                     [branch_id, copy_levels_from])
    else:
        rows = _rows("""INSERT INTO inventory (branch_id, product_id) SELECT %s, id FROM products
                        ON CONFLICT (branch_id, product_id) DO NOTHING RETURNING 1""", [branch_id])
    return len(rows)


def branch_open_work(branch_id: int) -> dict[str, int]:
    """What would be stranded if the branch were closed."""
    return _rows("""SELECT
        (SELECT count(*) FROM orders WHERE fulfillment_branch_id = %s
            AND status IN ('pending', 'awaiting_payment', 'held_for_review', 'paid', 'processing', 'dispatched'))
            AS open_orders,
        (SELECT coalesce(sum(quantity_on_hand), 0) FROM inventory WHERE branch_id = %s) AS units_on_hand""",
                 [branch_id, branch_id])[0]


# ----------------------------------------------------------------------------- prices
def record_price_change(product_id, new_price: Decimal) -> None:
    """Keep price_history (used to train the pricing model) in step with manual price edits."""
    _rows("""UPDATE price_history SET effective_to = now()
             WHERE product_id = %s AND effective_to IS NULL AND effective_from < now()""", [product_id])
    _rows("""INSERT INTO price_history (product_id, price_kes, source) VALUES (%s, %s, 'manual')""",
          [product_id, new_price])


# ----------------------------------------------------------------------------- orders
TRANSITIONS = {
    # name: (allowed from, new status, label)
    "pack": ({"paid"}, "processing", "Start packing"),
    "dispatch": ({"paid", "processing"}, "dispatched", "Mark dispatched"),
    "deliver": ({"dispatched", "paid", "processing"}, "delivered", "Mark delivered / collected"),
    "cancel": ({"pending", "awaiting_payment"}, "cancelled", "Cancel unpaid order"),
    "refund": ({"paid", "processing"}, "refunded", "Refund and restock"),
}


def allowed_transitions(order) -> list[str]:
    names = [n for n, (src, _, _) in TRANSITIONS.items() if order.status in src]
    if order.status in ("paid", "processing") and not order.is_delivery and "dispatch" in names:
        names.remove("dispatch")                          # pickup orders go straight to collected
    if order.status in ("paid", "processing") and order.is_delivery and "deliver" in names:
        names.remove("deliver")                           # delivery orders must be dispatched first
    return names


def _lock(order_id) -> dict[str, Any]:
    rows = _rows("""SELECT id, order_number, status::text AS status, fulfillment_branch_id,
                           delivery_sub_county_id FROM orders WHERE id = %s FOR UPDATE""", [order_id])
    if not rows:
        raise ValidationError("Order not found")
    return rows[0]


def _release_reservations(order: dict[str, Any]) -> None:
    _rows("""INSERT INTO inventory_movements (branch_id, product_id, delta_reserved, reason, reference)
             SELECT branch_id, product_id, -sum(delta_reserved), 'reservation_release', reference
             FROM inventory_movements WHERE reference = %s AND branch_id = %s
             GROUP BY branch_id, product_id, reference HAVING sum(delta_reserved) > 0""",
          [order["order_number"], order["fulfillment_branch_id"]])


def transition(order_id, name: str, note: str | None, user) -> str:
    if name not in TRANSITIONS:
        raise ValidationError("Unknown action")
    src, target, label = TRANSITIONS[name]
    with transaction.atomic():
        order = _lock(order_id)
        if order["status"] not in src:
            raise ValidationError(f"{order['order_number']} is {order['status'].replace('_', ' ')}; can't {label.lower()}.")
        reason = note or None
        if name == "cancel":
            _release_reservations(order)
            reason = note or f"Cancelled by {user.get_username()}"
        elif name == "refund":
            # Stock left the shelf when payment came in: put it back.
            _rows("""INSERT INTO inventory_movements (branch_id, product_id, delta_on_hand, reason, reference)
                     SELECT %s, product_id, quantity, 'return', %s FROM order_items WHERE order_id = %s""",
                  [order["fulfillment_branch_id"], order["order_number"], order["id"]])
            reason = note or f"Refunded by {user.get_username()} - send the M-Pesa reversal"
        elif name == "dispatch":
            _rows("UPDATE deliveries SET dispatched_at = coalesce(dispatched_at, now()) WHERE order_id = %s", [order["id"]])
        elif name == "deliver":
            _rows("""UPDATE deliveries SET dispatched_at = coalesce(dispatched_at, now()),
                            delivered_at = coalesce(delivered_at, now()) WHERE order_id = %s""", [order["id"]])
        _rows("UPDATE orders SET status = %s, status_reason = coalesce(%s, status_reason) WHERE id = %s",
              [target, reason, order["id"]])
    return target


def order_lines(order_id) -> list[dict[str, Any]]:
    return _rows("""SELECT oi.line_no, p.sku, p.name, p.slug, oi.quantity, oi.base_price_kes, oi.unit_price_kes,
                           oi.line_total_kes
                    FROM order_items oi JOIN products p ON p.id = oi.product_id
                    WHERE oi.order_id = %s ORDER BY oi.line_no""", [order_id])


def product_stock(product_id) -> list[dict[str, Any]]:
    return _rows("""SELECT b.id AS branch_id, b.name AS branch, i.quantity_on_hand AS on_hand,
                           i.quantity_reserved AS reserved, i.quantity_on_hand - i.quantity_reserved AS available,
                           i.reorder_level
                    FROM branches b LEFT JOIN inventory i ON i.branch_id = b.id AND i.product_id = %s
                    WHERE b.is_active ORDER BY b.name""", [product_id])


# ----------------------------------------------------------------------------- calls into the API's own rules
def run_api(fn, *args):
    """Run an async api/services function on its own short-lived connection."""
    from api.db import CONNECT_KWARGS, conninfo
    from psycopg import AsyncConnection

    async def main():
        async with await AsyncConnection.connect(conninfo(), **CONNECT_KWARGS) as conn:
            return await fn(conn, *args)

    if sys.platform == "win32":
        return asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(main())


def api_error_message(exc: Exception) -> str:
    return getattr(exc, "message", None) or str(exc)


def review_order(order_number: str, decision: str, notes: str | None) -> dict[str, Any]:
    from api.services.checkout import review_order as api_review
    return run_api(api_review, order_number, decision, notes)


def reset_customer_password(phone_e164: str) -> dict[str, Any]:
    from api.services.accounts import admin_reset_password
    return run_api(admin_reset_password, phone_e164)


# ----------------------------------------------------------------------------- dashboard
def attention_counts(branch_id: int | None) -> dict[str, int]:
    where, params = ("AND fulfillment_branch_id = %s", [branch_id]) if branch_id else ("", [])
    sw, sp = ("AND branch_id = %s", [branch_id]) if branch_id else ("", [])
    fw, fp = ("AND (branch_id IS NULL OR branch_id = %s)", [branch_id]) if branch_id else ("", [])
    aw, ap = ("AND a.branch_id = %s", [branch_id]) if branch_id else ("", [])
    row = _rows(f"""
        SELECT
          (SELECT count(*) FROM orders WHERE status = 'held_for_review' {where}) AS review,
          (SELECT count(*) FROM orders WHERE status IN ('paid', 'processing') {where}) AS to_fulfil,
          (SELECT count(*) FROM orders WHERE status = 'dispatched' {where}) AS on_the_way,
          (SELECT count(*) FROM orders WHERE status = 'awaiting_payment' {where}) AS awaiting_payment,
          (SELECT count(*) FROM orders WHERE placed_at >= date_trunc('day', now() AT TIME ZONE 'Africa/Nairobi')
                                              AT TIME ZONE 'Africa/Nairobi' {where}) AS today,
          (SELECT count(*) FROM stock_levels WHERE state = 'out_of_stock' AND product_on_sale {sw}) AS out_of_stock,
          (SELECT count(*) FROM stock_levels WHERE state = 'low_stock' AND product_on_sale {sw}) AS low_stock,
          (SELECT count(*) FROM quote_requests WHERE status = 'new') AS new_leads,
          (SELECT count(*) FROM flash_sales WHERE is_active AND now() >= starts_at AND now() < ends_at
              {fw}) AS live_flash,
          (SELECT count(*) FROM stock_alerts a JOIN inventory i ON i.branch_id = a.branch_id
              AND i.product_id = a.product_id
           WHERE a.notified_at IS NULL AND i.quantity_on_hand - i.quantity_reserved > 0 {aw}) AS alerts_ready""",
                params * 5 + sp * 2 + fp + ap)[0]
    return {k: int(v or 0) for k, v in row.items()}


# ----------------------------------------------------------------------------- flash sales
def flash_sold(sale_ids: list[int]) -> dict[int, int]:
    """Units sold at each sale's price (cancelled/refunded orders give units back)."""
    if not sale_ids:
        return {}
    rows = _rows("""SELECT oi.flash_sale_id AS id, sum(oi.quantity)::int AS sold
                    FROM order_items oi JOIN orders o ON o.id = oi.order_id
                    WHERE oi.flash_sale_id = ANY(%s) AND o.status NOT IN ('cancelled', 'refunded')
                    GROUP BY oi.flash_sale_id""", [list(sale_ids)])
    return {r["id"]: r["sold"] for r in rows}


def flash_has_orders(sale_id: int) -> bool:
    return bool(_rows("SELECT 1 FROM order_items WHERE flash_sale_id = %s LIMIT 1", [sale_id]))


def product_floor(product_id) -> Decimal:
    """Lowest price the shop may charge (cost + 5%, the products.min_price_kes generated column)."""
    return _rows("SELECT min_price_kes FROM products WHERE id = %s", [product_id])[0]["min_price_kes"]


def overlapping_flash_sale(product_id, branch_id, starts_at, ends_at, exclude_id=None) -> int | None:
    rows = _rows("""SELECT id FROM flash_sales
                    WHERE is_active AND product_id = %s AND id <> coalesce(%s, -1)
                      AND (branch_id IS NULL OR %s::int IS NULL OR branch_id = %s::int)
                      AND starts_at < %s AND ends_at > %s LIMIT 1""",
                 [product_id, exclude_id, branch_id, branch_id, ends_at, starts_at])
    return rows[0]["id"] if rows else None


# ----------------------------------------------------------------------------- back-in-stock requests
def alert_availability(alert_ids: list[int]) -> dict[int, int]:
    if not alert_ids:
        return {}
    rows = _rows("""SELECT a.id, coalesce(i.quantity_on_hand - i.quantity_reserved, 0) AS available
                    FROM stock_alerts a LEFT JOIN inventory i ON i.branch_id = a.branch_id AND i.product_id = a.product_id
                    WHERE a.id = ANY(%s)""", [list(alert_ids)])
    return {r["id"]: r["available"] for r in rows}
