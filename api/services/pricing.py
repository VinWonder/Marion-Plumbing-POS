"""Online dynamic pricing: point-in-time features -> shared derive_pricing() -> RandomForest multiplier."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from psycopg import AsyncConnection

from ml.features import derive_pricing
from ml.rules import price_step, round_shelf_price

from ..errors import ApiError
from ..registry import ModelRegistry
from .common import get_branch
from .engagement import live_flash_sales, public_flash

DEFAULT_GUARDRAILS = {"min_multiplier": 0.85, "max_multiplier": 1.30}

PRICING_SQL = """
WITH req AS (
    SELECT * FROM unnest(%(pids)s::uuid[], %(qtys)s::int[]) WITH ORDINALITY AS r(product_id, quantity, idx)
), today AS (
    SELECT (now() AT TIME ZONE 'Africa/Nairobi')::date AS d
)
SELECT req.idx, p.id::text AS product_id, p.sku, p.name, req.quantity,
       p.base_price_kes::float8 AS base_price_kes, p.min_price_kes::float8 AS min_price_kes,
       p.weight_kg::float8 AS weight_kg, p.volume_cm3::float8 AS volume_cm3,
       cat.slug AS category, coalesce(parent.slug, cat.slug) AS category_group,
       coalesce(inv.quantity_on_hand, 0) AS stock_at_branch,
       coalesce(inv.quantity_on_hand - inv.quantity_reserved, 0) AS available,
       coalesce(inv.reorder_level, 5) AS reorder_level,
       coalesce(dm.d7, 0)::float8 AS demand_7d, coalesce(dm.d30, 0)::float8 AS demand_30d,
       coalesce(vw.v7, 0)::float8 AS views_7d, coalesce(vw.v30, 0)::float8 AS views_30d,
       today.d AS day
FROM req
CROSS JOIN today
JOIN products p        ON p.id = req.product_id AND p.is_active
JOIN categories cat    ON cat.id = p.category_id
LEFT JOIN categories parent ON parent.id = cat.parent_id
LEFT JOIN inventory inv ON inv.product_id = p.id AND inv.branch_id = %(branch_id)s
LEFT JOIN LATERAL (
    SELECT sum(oi.quantity) FILTER (WHERE (o.placed_at AT TIME ZONE 'Africa/Nairobi')::date >= today.d - 7) AS d7,
           sum(oi.quantity) AS d30
    FROM order_items oi
    JOIN orders o ON o.id = oi.order_id
    LEFT JOIN fraud_labels fl ON fl.order_id = o.id
    WHERE oi.product_id = p.id AND o.status <> 'cancelled' AND coalesce(fl.is_fraud, false) = false
      AND o.placed_at >= ((today.d - 30)::timestamp AT TIME ZONE 'Africa/Nairobi')
      AND o.placed_at <  (today.d::timestamp AT TIME ZONE 'Africa/Nairobi')
) dm ON true
LEFT JOIN LATERAL (
    SELECT count(*) FILTER (WHERE e.occurred_at >= ((today.d - 7)::timestamp AT TIME ZONE 'Africa/Nairobi')) AS v7,
           count(*) AS v30
    FROM user_events e
    WHERE e.product_id = p.id AND e.kind = 'product_view'
      AND e.occurred_at >= ((today.d - 30)::timestamp AT TIME ZONE 'Africa/Nairobi')
      AND e.occurred_at <  (today.d::timestamp AT TIME ZONE 'Africa/Nairobi')
) vw ON true
"""


async def latest_diesel(conn: AsyncConnection) -> float:
    cur = await conn.execute("""
        SELECT diesel_kes_per_l::float8 AS v FROM fuel_price_index
        WHERE region = 'Nairobi' AND effective_from <= (now() AT TIME ZONE 'Africa/Nairobi')::date
        ORDER BY effective_from DESC LIMIT 1""")
    row = await cur.fetchone()
    return row["v"] if row else 170.0


async def price_items(conn: AsyncConnection, registry: ModelRegistry, items: list[tuple[str, int]],
                      branch_id: int | None, customer_kind: str = "retail", channel: str = "web"
                      ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return (branch, priced lines) in request order. Raises 404 if any product is unknown/inactive."""
    branch = await get_branch(conn, branch_id)
    pids = [str(p) for p, _ in items]
    cur = await conn.execute(PRICING_SQL, {"pids": pids, "qtys": [q for _, q in items], "branch_id": branch["id"]})
    rows = sorted(await cur.fetchall(), key=lambda r: r["idx"])
    found = {r["product_id"] for r in rows}
    unknown = sorted({p for p in pids if p not in found})
    if unknown:
        raise ApiError(404, "product_not_found", "Some products are unavailable", {"product_ids": unknown})

    frame = pd.DataFrame(rows)
    frame["day"] = pd.to_datetime(frame["day"]).astype("datetime64[ns]")
    frame["diesel_kes_per_l"] = await latest_diesel(conn)
    frame["customer_kind"], frame["channel"], frame["branch_code"] = customer_kind, channel, branch["code"]
    derive_pricing(frame)

    model = registry.get("dynamic_pricing")
    predicted = await registry.predict("dynamic_pricing", frame)
    guard = (model.payload.get("guardrails") if model else None) or DEFAULT_GUARDRAILS
    sales = await live_flash_sales(conn, list(dict.fromkeys(pids)), branch["id"])
    lines = []
    for i, row in frame.iterrows():
        raw = float(predicted[i]) if predicted is not None else None
        applied = 1.0 if raw is None or not np.isfinite(raw) else float(
            np.clip(raw, guard["min_multiplier"], guard["max_multiplier"]))
        base = float(row["base_price_kes"])
        step = price_step(base)
        floor = math.ceil(float(row["min_price_kes"]) / step) * step       # never sell below cost + 5%
        unit = max(round_shelf_price(base * applied, base), float(floor))
        qty = int(row["quantity"])
        # A running flash sale wins when it is cheaper and still has the units. The owner sets its price
        # on purpose, so the cost + 5% floor (which guards the automatic pricing) does not apply to it.
        sale = sales.get(row["product_id"])
        flash, regular = None, unit
        if sale and (sale["remaining"] is None or qty <= sale["remaining"]):
            sale_unit = float(sale["sale_price_kes"])
            if sale_unit < unit:
                unit, flash = sale_unit, sale
        lines.append({
            "product_id": row["product_id"], "sku": row["sku"], "name": row["name"], "quantity": qty,
            "base_price_kes": base, "unit_price_kes": unit, "line_total_kes": round(unit * qty, 2),
            "multiplier_predicted": round(raw, 4) if raw is not None else None,
            "multiplier_applied": round(unit / base, 4),
            "available_at_branch": int(row["available"]), "reorder_level": int(row["reorder_level"]),
            "weight_kg": float(row["weight_kg"]), "volume_cm3": float(row["volume_cm3"]),
            "pricing_model_id": model.model_id if model else None,
            "flash_sale_id": flash["id"] if flash else None, "flash": public_flash(flash, regular),
        })
    return branch, lines
