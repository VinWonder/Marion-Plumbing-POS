"""Flash sales, verified-buyer reviews and back-in-stock alerts.

* Flash sales are applied inside pricing.price_items, so every price the shop shows or charges agrees, and a
  sale price is the owner's choice (the cost + 5% floor only guards automatic pricing). Units sold count order lines tagged with the sale (cancelled
  and refunded orders give their units back). The cap is re-checked under a row lock when the order is placed.
* Only signed-in customers with a paid order containing the product can review it (one review per product,
  editable). Reviews publish immediately; staff can hide them in the back office.
* Stock alerts record who wants a product at a branch; the back office lists the ones that can be met.
"""
from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from ..errors import ApiError, not_found
from .common import get_branch

ENSURE_SQL = [
    """CREATE TABLE IF NOT EXISTS flash_sales (
        id              bigserial PRIMARY KEY,
        product_id      uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        branch_id       integer REFERENCES branches(id),            -- NULL = every branch
        sale_price_kes  numeric(12,2) NOT NULL CHECK (sale_price_kes > 0),
        starts_at       timestamptz NOT NULL,
        ends_at         timestamptz NOT NULL,
        units_cap       integer CHECK (units_cap > 0),             -- NULL = no limit
        is_active       boolean NOT NULL DEFAULT true,
        created_at      timestamptz NOT NULL DEFAULT now(),
        CHECK (ends_at > starts_at)
    )""",
    "CREATE INDEX IF NOT EXISTS flash_sales_live_idx ON flash_sales (product_id, ends_at) WHERE is_active",
    "ALTER TABLE order_items ADD COLUMN IF NOT EXISTS flash_sale_id bigint REFERENCES flash_sales(id)",
    "CREATE INDEX IF NOT EXISTS order_items_flash_idx ON order_items (flash_sale_id) WHERE flash_sale_id IS NOT NULL",
    """CREATE TABLE IF NOT EXISTS product_reviews (
        id              bigserial PRIMARY KEY,
        product_id      uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        customer_id     uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
        rating          smallint NOT NULL CHECK (rating BETWEEN 1 AND 5),
        title           text CHECK (char_length(title) <= 80),
        body            text CHECK (char_length(body) <= 1500),
        display_name    text NOT NULL,
        is_published    boolean NOT NULL DEFAULT true,
        staff_reply     text CHECK (char_length(staff_reply) <= 1000),
        created_at      timestamptz NOT NULL DEFAULT now(),
        updated_at      timestamptz NOT NULL DEFAULT now(),
        UNIQUE (product_id, customer_id)
    )""",
    "CREATE INDEX IF NOT EXISTS product_reviews_product_idx ON product_reviews (product_id) WHERE is_published",
    """CREATE TABLE IF NOT EXISTS stock_alerts (
        id              bigserial PRIMARY KEY,
        product_id      uuid NOT NULL REFERENCES products(id) ON DELETE CASCADE,
        branch_id       integer NOT NULL REFERENCES branches(id),
        phone_e164      text NOT NULL,
        customer_id     uuid REFERENCES customers(id) ON DELETE SET NULL,
        created_at      timestamptz NOT NULL DEFAULT now(),
        notified_at     timestamptz
    )""",
    """CREATE UNIQUE INDEX IF NOT EXISTS stock_alerts_open_uq
        ON stock_alerts (product_id, branch_id, phone_e164) WHERE notified_at IS NULL""",
]

MAX_OPEN_ALERTS_PER_PHONE = 20
PAID_STATUSES = ("paid", "processing", "dispatched", "delivered")

# Units already sold at a sale's price (open and completed orders; cancelled/refunded give units back).
SOLD_SQL = """
    SELECT coalesce(sum(oi.quantity), 0)::int FROM order_items oi JOIN orders o ON o.id = oi.order_id
    WHERE oi.flash_sale_id = fs.id AND o.status NOT IN ('cancelled', 'refunded')"""


async def ensure_schema(conn: AsyncConnection) -> None:
    for sql in ENSURE_SQL:
        await conn.execute(sql)


# ----------------------------------------------------------------------------- flash sales
async def live_flash_sales(conn: AsyncConnection, product_ids: list[str], branch_id: int) -> dict[str, dict[str, Any]]:
    """The best running sale per product at a branch (lowest price first), with units left."""
    if not product_ids:
        return {}
    cur = await conn.execute(f"""
        SELECT DISTINCT ON (fs.product_id) fs.product_id::text AS product_id, fs.id,
               fs.sale_price_kes::float8 AS sale_price_kes, fs.starts_at, fs.ends_at, fs.units_cap,
               ({SOLD_SQL}) AS sold
        FROM flash_sales fs
        WHERE fs.is_active AND fs.product_id = ANY(%s::uuid[]) AND (fs.branch_id IS NULL OR fs.branch_id = %s)
          AND now() >= fs.starts_at AND now() < fs.ends_at
        ORDER BY fs.product_id, fs.sale_price_kes, fs.ends_at""", (product_ids, branch_id))
    out = {}
    for r in await cur.fetchall():
        remaining = None if r["units_cap"] is None else max(0, r["units_cap"] - r["sold"])
        if remaining == 0:
            continue                                    # sold out: normal price again
        out[r["product_id"]] = {**r, "remaining": remaining}
    return out


def public_flash(sale: dict[str, Any] | None, regular_price_kes: float | None = None) -> dict[str, Any] | None:
    """The sale as the shop shows it; regular_price_kes is what the item sells for when no sale runs."""
    if not sale:
        return None
    return {"id": sale["id"], "sale_price_kes": sale["sale_price_kes"], "ends_at": sale["ends_at"],
            "units_cap": sale["units_cap"], "sold": sale["sold"], "remaining": sale["remaining"],
            "regular_price_kes": regular_price_kes}


async def flash_sales_page(conn: AsyncConnection, registry, branch_id: int | None, limit: int = 24) -> dict[str, Any]:
    """Running sales at the branch as product cards, soonest-ending first, plus the next one coming up."""
    from .catalog import product_cards        # catalog imports this module

    branch = await get_branch(conn, branch_id)
    cur = await conn.execute("""
        SELECT fs.product_id::text AS product_id, min(fs.ends_at) AS ends_at
        FROM flash_sales fs JOIN products p ON p.id = fs.product_id AND p.is_active
        WHERE fs.is_active AND (fs.branch_id IS NULL OR fs.branch_id = %s)
          AND now() >= fs.starts_at AND now() < fs.ends_at
        GROUP BY fs.product_id ORDER BY min(fs.ends_at) LIMIT %s""", (branch["id"], limit * 2))
    ids = [r["product_id"] for r in await cur.fetchall()]
    cards = [c for c in await product_cards(conn, registry, ids, branch) if c.get("flash")][:limit]
    cur = await conn.execute("""
        SELECT min(starts_at) AS starts_at FROM flash_sales
        WHERE is_active AND (branch_id IS NULL OR branch_id = %s) AND starts_at > now()""", (branch["id"],))
    upcoming = (await cur.fetchone())["starts_at"]
    ends = min((c["flash"]["ends_at"] for c in cards), default=None)
    return {"branch_id": branch["id"], "ends_at": ends, "next_starts_at": upcoming, "items": cards}


async def lock_flash_caps(conn: AsyncConnection, lines: list[dict[str, Any]]) -> None:
    """At order time: lock each sale used and make sure the units are still there (call inside the transaction)."""
    wanted: dict[int, int] = {}
    for line in lines:
        if line.get("f"):
            wanted[line["f"]] = wanted.get(line["f"], 0) + line["q"]
    for sale_id, qty in wanted.items():
        cur = await conn.execute("""SELECT id, units_cap, is_active, now() < ends_at AS running
                                    FROM flash_sales WHERE id = %s FOR UPDATE""", (sale_id,))
        sale = await cur.fetchone()
        if sale is None or not sale["is_active"] or not sale["running"]:
            raise ApiError(409, "flash_sale_ended", "A flash sale in your cart has ended. Check the new price and try again.")
        if sale["units_cap"] is not None:
            cur = await conn.execute(f"SELECT ({SOLD_SQL}) AS sold FROM flash_sales fs WHERE fs.id = %s", (sale_id,))
            sold = (await cur.fetchone())["sold"]
            if sold + qty > sale["units_cap"]:
                raise ApiError(409, "flash_sale_sold_out",
                               "The flash-sale units in your cart have just sold out. Check the new price and try again.",
                               {"left": max(0, sale["units_cap"] - sold)})


# ----------------------------------------------------------------------------- reviews
async def _product(conn: AsyncConnection, id_or_slug: str) -> str:
    from .catalog import resolve_product_id
    return await resolve_product_id(conn, id_or_slug)


async def reviews(conn: AsyncConnection, id_or_slug: str, customer_id: str | None, limit: int, offset: int,
                  sort: str = "recent") -> dict[str, Any]:
    pid = await _product(conn, id_or_slug)
    cur = await conn.execute("""
        SELECT count(*)::int AS count, round(avg(rating)::numeric, 2)::float8 AS average,
               count(*) FILTER (WHERE rating = 5)::int AS r5, count(*) FILTER (WHERE rating = 4)::int AS r4,
               count(*) FILTER (WHERE rating = 3)::int AS r3, count(*) FILTER (WHERE rating = 2)::int AS r2,
               count(*) FILTER (WHERE rating = 1)::int AS r1
        FROM product_reviews WHERE product_id = %s AND is_published""", (pid,))
    s = await cur.fetchone()
    order = {"recent": "r.created_at DESC", "high": "r.rating DESC, r.created_at DESC",
             "low": "r.rating ASC, r.created_at DESC"}[sort]
    cur = await conn.execute(f"""
        SELECT r.id, r.rating, r.title, r.body, r.display_name, r.staff_reply, r.created_at, r.updated_at
        FROM product_reviews r WHERE r.product_id = %s AND r.is_published
        ORDER BY {order} LIMIT %s OFFSET %s""", (pid, limit, offset))
    items = await cur.fetchall()
    mine = can_review = None
    if customer_id:
        cur = await conn.execute("""SELECT id, rating, title, body, is_published FROM product_reviews
                                    WHERE product_id = %s AND customer_id = %s""", (pid, customer_id))
        mine = await cur.fetchone()
        can_review = await _has_bought(conn, customer_id, pid)
    return {"product_id": pid, "count": s["count"], "average": s["average"],
            "distribution": {str(k): s[f"r{k}"] for k in range(5, 0, -1)},
            "items": items, "mine": mine, "can_review": can_review}


async def _has_bought(conn: AsyncConnection, customer_id: str, product_id: str) -> bool:
    cur = await conn.execute("""
        SELECT EXISTS (SELECT 1 FROM orders o JOIN order_items oi ON oi.order_id = o.id
                       WHERE o.customer_id = %s AND oi.product_id = %s AND o.status = ANY(%s::order_status[]))
               AS ok""", (customer_id, product_id, list(PAID_STATUSES)))
    return (await cur.fetchone())["ok"]


def _display_name(full_name: str) -> str:
    parts = (full_name or "").split()
    if not parts:
        return "Marion customer"
    return parts[0] if len(parts) == 1 else f"{parts[0]} {parts[-1][0]}."


async def save_review(conn: AsyncConnection, id_or_slug: str, customer_id: str, rating: int, title: str | None,
                      body: str | None) -> dict[str, Any]:
    pid = await _product(conn, id_or_slug)
    if not await _has_bought(conn, customer_id, pid):
        raise ApiError(403, "not_a_buyer", "Only customers who have bought this product can review it.")
    cur = await conn.execute("SELECT full_name FROM customers WHERE id = %s", (customer_id,))
    row = await cur.fetchone()
    if row is None:
        raise not_found("Customer")
    cur = await conn.execute("""
        INSERT INTO product_reviews (product_id, customer_id, rating, title, body, display_name)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (product_id, customer_id) DO UPDATE
           SET rating = EXCLUDED.rating, title = EXCLUDED.title, body = EXCLUDED.body,
               display_name = EXCLUDED.display_name, updated_at = now()
        RETURNING id, rating, title, body, display_name, is_published, created_at, updated_at""",
                             (pid, customer_id, rating, title or None, body or None, _display_name(row["full_name"])))
    return await cur.fetchone()


async def delete_review(conn: AsyncConnection, id_or_slug: str, customer_id: str) -> None:
    pid = await _product(conn, id_or_slug)
    await conn.execute("DELETE FROM product_reviews WHERE product_id = %s AND customer_id = %s", (pid, customer_id))


# ----------------------------------------------------------------------------- back-in-stock alerts
async def create_stock_alert(conn: AsyncConnection, id_or_slug: str, branch_id: int | None, phone: str,
                             customer_id: str | None) -> dict[str, Any]:
    pid = await _product(conn, id_or_slug)
    branch = await get_branch(conn, branch_id)
    cur = await conn.execute("SELECT count(*)::int AS n FROM stock_alerts WHERE phone_e164 = %s AND notified_at IS NULL",
                             (phone,))
    if (await cur.fetchone())["n"] >= MAX_OPEN_ALERTS_PER_PHONE:
        raise ApiError(429, "too_many_alerts", "This number is already waiting on 20 products.")
    await conn.execute("""
        INSERT INTO stock_alerts (product_id, branch_id, phone_e164, customer_id) VALUES (%s, %s, %s, %s)
        ON CONFLICT (product_id, branch_id, phone_e164) WHERE notified_at IS NULL DO NOTHING""",
                       (pid, branch["id"], phone, customer_id))
    return {"product_id": pid, "branch_id": branch["id"], "branch_name": branch["name"], "phone_e164": phone,
            "message": f"We'll WhatsApp you when it's back at {branch['name']}."}
