"""Catalogue read models: product cards, search, storefront shelves, stock, Fundi Bundler recommendations."""
from __future__ import annotations

import time
from typing import Any

from psycopg import AsyncConnection

from ml.pipelines import SEGMENT_LABELS

from ..errors import not_found
from ..registry import ModelRegistry
from .common import get_branch, stock_message
from .pricing import price_items

POPULARITY_CTE = """
pop AS (
    SELECT oi.product_id, sum(oi.quantity)::int AS units
    FROM order_items oi JOIN orders o ON o.id = oi.order_id
    WHERE o.placed_at > now() - interval '90 days' AND o.status NOT IN ('cancelled', 'refunded')
    GROUP BY oi.product_id
)"""

_price_cache: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}
PRICE_CACHE_SECONDS = 60


async def display_prices(conn: AsyncConnection, registry: ModelRegistry, product_ids: list[str],
                         branch_id: int) -> dict[str, dict[str, Any]]:
    """Single-unit dynamic shelf prices, cached briefly so listing pages stay fast."""
    now = time.monotonic()
    out: dict[str, dict[str, Any]] = {}
    missing = []
    for pid in product_ids:
        hit = _price_cache.get((pid, branch_id))
        if hit and hit[0] > now:
            out[pid] = hit[1]
        else:
            missing.append(pid)
    if missing:
        _, lines = await price_items(conn, registry, [(pid, 1) for pid in missing], branch_id)
        for line in lines:
            entry = {"price_kes": line["unit_price_kes"], "multiplier": line["multiplier_applied"],
                     "flash": line["flash"]}
            _price_cache[(line["product_id"], branch_id)] = (now + PRICE_CACHE_SECONDS, entry)
            out[line["product_id"]] = entry
    return out


CARDS_SQL = """
SELECT p.id::text AS id, p.sku, p.name, p.slug, p.size_spec, p.base_price_kes::float8 AS base_price_kes,
       br.name AS brand, cat.slug AS category, cat.name AS category_name,
       seg.segment_label AS segment, coalesce((seg.features->>'is_trending')::boolean, false) AS is_trending,
       coalesce(inv.quantity_on_hand - inv.quantity_reserved, 0) AS available,
       coalesce(inv.reorder_level, 5) AS reorder_level,
       (SELECT coalesce(sum(i2.quantity_on_hand - i2.quantity_reserved), 0)::int
          FROM inventory i2 JOIN branches b2 ON b2.id = i2.branch_id AND b2.is_active
         WHERE i2.product_id = p.id) AS available_all_branches,
       rv.rating_avg, coalesce(rv.rating_count, 0) AS rating_count
FROM products p
LEFT JOIN LATERAL (
    SELECT round(avg(r.rating)::numeric, 1)::float8 AS rating_avg, count(*)::int AS rating_count
    FROM product_reviews r WHERE r.product_id = p.id AND r.is_published) rv ON true
LEFT JOIN brands br     ON br.id = p.brand_id
JOIN categories cat     ON cat.id = p.category_id
LEFT JOIN LATERAL (
    SELECT s.segment_label, s.features FROM product_segments s JOIN ml_models m ON m.id = s.model_id AND m.is_active
    WHERE s.product_id = p.id) seg ON true
LEFT JOIN inventory inv ON inv.product_id = p.id AND inv.branch_id = %(branch_id)s
WHERE p.id = ANY(%(ids)s::uuid[]) AND p.is_active
"""


async def product_cards(conn: AsyncConnection, registry: ModelRegistry, product_ids: list[str],
                        branch: dict[str, Any]) -> list[dict[str, Any]]:
    if not product_ids:
        return []
    cur = await conn.execute(CARDS_SQL, {"ids": product_ids, "branch_id": branch["id"]})
    rows = {r["id"]: r for r in await cur.fetchall()}
    ordered = [rows[pid] for pid in product_ids if pid in rows]
    prices = await display_prices(conn, registry, [r["id"] for r in ordered], branch["id"])
    for r in ordered:
        r.update(prices[r["id"]])
        available = r.pop("available")
        r["stock"] = {"branch_id": branch["id"], "branch_name": branch["name"], "available": available,
                      "message": stock_message(available, r.pop("reorder_level"), branch["name"])}
    return ordered


# ----------------------------------------------------------------------------- reference data
async def categories(conn: AsyncConnection) -> list[dict[str, Any]]:
    cur = await conn.execute("""
        SELECT c.id, c.slug, c.name, parent.slug AS parent_slug,
               (SELECT count(*) FROM products p WHERE p.category_id = c.id AND p.is_active)::int AS product_count
        FROM categories c LEFT JOIN categories parent ON parent.id = c.parent_id ORDER BY c.id""")
    return await cur.fetchall()


async def brands(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Brands with at least one active product, biggest range first, with their most common top-level category."""
    cur = await conn.execute("""
        SELECT br.name, count(*)::int AS product_count,
               mode() WITHIN GROUP (ORDER BY coalesce(parent.slug, c.slug)) AS top_category
        FROM brands br
        JOIN products p ON p.brand_id = br.id AND p.is_active
        JOIN categories c ON c.id = p.category_id
        LEFT JOIN categories parent ON parent.id = c.parent_id
        GROUP BY br.id ORDER BY product_count DESC, br.name""")
    return await cur.fetchall()


async def branches(conn: AsyncConnection) -> list[dict[str, Any]]:
    cur = await conn.execute("""
        SELECT b.id, b.code, b.name, b.street_address, b.lat, b.lng, b.whatsapp_e164, sc.name AS sub_county
        FROM branches b JOIN sub_counties sc ON sc.id = b.sub_county_id WHERE b.is_active ORDER BY b.id""")
    return await cur.fetchall()


async def locations(conn: AsyncConnection) -> list[dict[str, Any]]:
    cur = await conn.execute("""
        SELECT c.id AS county_id, c.name AS county, c.region,
               coalesce(json_agg(json_build_object('id', sc.id, 'name', sc.name) ORDER BY sc.name)
                        FILTER (WHERE sc.id IS NOT NULL), '[]'::json) AS sub_counties
        FROM counties c LEFT JOIN sub_counties sc ON sc.county_id = c.id
        GROUP BY c.id ORDER BY c.name""")
    return await cur.fetchall()


# ----------------------------------------------------------------------------- search
SEARCH_SQL = f"""
WITH {POPULARITY_CTE}
SELECT s.product_id::text AS product_id, s.score, s.matched_via, coalesce(pop.units, 0) AS popularity
FROM search_products(%(q)s, 60) s
JOIN products p     ON p.id = s.product_id
JOIN categories cat ON cat.id = p.category_id
LEFT JOIN categories parent ON parent.id = cat.parent_id
LEFT JOIN pop       ON pop.product_id = s.product_id
WHERE %(category)s::text IS NULL OR cat.slug = %(category)s::text OR parent.slug = %(category)s::text
ORDER BY s.score DESC, popularity DESC, p.name
LIMIT %(limit)s
"""


async def search(conn: AsyncConnection, registry: ModelRegistry, q: str, limit: int, category: str | None,
                 branch_id: int | None) -> dict[str, Any]:
    branch = await get_branch(conn, branch_id)
    cur = await conn.execute(SEARCH_SQL, {"q": q, "category": category, "limit": limit})
    hits = await cur.fetchall()
    cards = await product_cards(conn, registry, [h["product_id"] for h in hits], branch)
    by_id = {c["id"]: c for c in cards}
    results = [{**by_id[h["product_id"]], "match": {"score": round(h["score"], 3), "via": h["matched_via"]}}
               for h in hits if h["product_id"] in by_id]
    interpreted = None
    if hits and hits[0]["matched_via"].startswith("alias:"):
        interpreted = hits[0]["matched_via"].split(":", 1)[1]
    suggestion = None
    if not hits:
        cur = await conn.execute("""
            SELECT name FROM products WHERE is_active AND similarity(lower(name), lower(%s)) > 0.12
            ORDER BY similarity(lower(name), lower(%s)) DESC LIMIT 1""", (q, q))
        row = await cur.fetchone()
        suggestion = row["name"] if row else None
    return {"query": q, "interpreted_as": interpreted, "did_you_mean": suggestion, "results": results}


# ----------------------------------------------------------------------------- listings
SORTS = {"popular": "popularity DESC, p.name", "price_asc": "p.base_price_kes ASC", "price_desc": "p.base_price_kes DESC",
         "name": "p.name ASC", "newest": "p.created_at DESC"}


async def list_products(conn: AsyncConnection, registry: ModelRegistry, *, category: str | None,
                        segment: str | None, brand: str | None, min_price: float | None, max_price: float | None,
                        in_stock: bool, sort: str, page: int, page_size: int, branch_id: int | None) -> dict[str, Any]:
    branch = await get_branch(conn, branch_id)
    params = {"category": category, "segment": segment, "brand": brand, "min_price": min_price,
              "max_price": max_price, "in_stock": in_stock, "branch_id": branch["id"],
              "limit": page_size, "offset": (page - 1) * page_size}
    cur = await conn.execute(f"""
        WITH {POPULARITY_CTE}
        SELECT p.id::text AS id, coalesce(pop.units, 0) AS popularity, count(*) OVER () AS total
        FROM products p
        JOIN categories cat ON cat.id = p.category_id
        LEFT JOIN categories parent ON parent.id = cat.parent_id
        LEFT JOIN brands br ON br.id = p.brand_id
        LEFT JOIN v_active_segments seg ON seg.product_id = p.id
        LEFT JOIN inventory inv ON inv.product_id = p.id AND inv.branch_id = %(branch_id)s
        LEFT JOIN pop ON pop.product_id = p.id
        WHERE p.is_active
          AND (%(category)s::text IS NULL OR cat.slug = %(category)s::text OR parent.slug = %(category)s::text)
          AND (%(segment)s::text IS NULL OR seg.segment_label = %(segment)s::text)
          AND (%(brand)s::text IS NULL OR lower(br.name) = lower(%(brand)s::text))
          AND (%(min_price)s::numeric IS NULL OR p.base_price_kes >= %(min_price)s::numeric)
          AND (%(max_price)s::numeric IS NULL OR p.base_price_kes <= %(max_price)s::numeric)
          AND (NOT %(in_stock)s::boolean OR coalesce(inv.quantity_on_hand - inv.quantity_reserved, 0) > 0)
        ORDER BY {SORTS[sort]}
        LIMIT %(limit)s OFFSET %(offset)s""", params)
    rows = await cur.fetchall()
    return {"page": page, "page_size": page_size, "total": rows[0]["total"] if rows else 0,
            "items": await product_cards(conn, registry, [r["id"] for r in rows], branch)}


async def products_by_ids(conn: AsyncConnection, registry: ModelRegistry, ids: list[str],
                          branch_id: int | None) -> list[dict[str, Any]]:
    """Live cards (price, stock) for specific active products, in the order requested; unknown ids are skipped."""
    branch = await get_branch(conn, branch_id)
    cur = await conn.execute("SELECT id::text AS id FROM products WHERE is_active AND id = ANY(%s::uuid[])", (ids,))
    found = {r["id"] for r in await cur.fetchall()}
    cards = {c["id"]: c for c in await product_cards(conn, registry, [i for i in ids if i in found], branch)}
    return [cards[i] for i in ids if i in cards]


async def storefront(conn: AsyncConnection, registry: ModelRegistry, per_shelf: int,
                     branch_id: int | None) -> dict[str, Any]:
    """Shelves for the home page, driven by the active K-Means segmentation."""
    branch = await get_branch(conn, branch_id)
    cur = await conn.execute(f"""
        WITH {POPULARITY_CTE}
        SELECT s.product_id::text AS id, s.segment_label,
               coalesce((s.features->>'trend_score')::float8, 0) AS trend_score,
               coalesce((s.features->>'is_trending')::boolean, false) AS is_trending,
               coalesce(pop.units, 0) AS popularity
        FROM product_segments s
        JOIN ml_models m ON m.id = s.model_id AND m.is_active
        JOIN products p ON p.id = s.product_id AND p.is_active
        LEFT JOIN pop ON pop.product_id = s.product_id""")
    rows = await cur.fetchall()
    shelves: list[tuple[str, list[str]]] = []
    trending = sorted((r for r in rows if r["is_trending"]), key=lambda r: -r["trend_score"])[:per_shelf]
    if trending:
        shelves.append(("Top Trending", [r["id"] for r in trending]))
    labels = sorted({r["segment_label"] for r in rows},
                    key=lambda l: SEGMENT_LABELS.index(l) if l in SEGMENT_LABELS else len(SEGMENT_LABELS))
    for label in labels:
        members = sorted((r for r in rows if r["segment_label"] == label), key=lambda r: -r["popularity"])
        shelves.append((label, [r["id"] for r in members[:per_shelf]]))
    all_ids = list(dict.fromkeys(pid for _, ids in shelves for pid in ids))
    cards = {c["id"]: c for c in await product_cards(conn, registry, all_ids, branch)}
    return {"branch": {"id": branch["id"], "name": branch["name"]},
            "shelves": [{"title": title, "key": title.lower().replace(" ", "_").replace("-", "_"),
                         "products": [cards[i] for i in ids if i in cards]} for title, ids in shelves]}


# ----------------------------------------------------------------------------- product detail + stock
async def resolve_product_id(conn: AsyncConnection, id_or_slug: str) -> str:
    cur = await conn.execute("""
        SELECT id::text AS id FROM products
        WHERE is_active AND (slug = lower(%(v)s) OR sku = upper(%(v)s)
              OR (%(v)s ~* '^[0-9a-f-]{36}$' AND id::text = lower(%(v)s)))""", {"v": id_or_slug})
    row = await cur.fetchone()
    if row is None:
        raise not_found("Product")
    return row["id"]


async def product_stock(conn: AsyncConnection, product_id: str) -> list[dict[str, Any]]:
    cur = await conn.execute("""
        SELECT branch_id, branch_name, available, stock_state, updated_at,
               (SELECT reorder_level FROM inventory i WHERE i.branch_id = v.branch_id AND i.product_id = v.product_id)
                   AS reorder_level
        FROM v_stock_status v WHERE product_id = %s ORDER BY branch_id""", (product_id,))
    rows = await cur.fetchall()
    for r in rows:
        r["message"] = stock_message(r["available"], r.pop("reorder_level"), r["branch_name"])
    return rows


async def product_detail(conn: AsyncConnection, registry: ModelRegistry, id_or_slug: str,
                         branch_id: int | None) -> dict[str, Any]:
    pid = await resolve_product_id(conn, id_or_slug)
    branch = await get_branch(conn, branch_id)
    card = (await product_cards(conn, registry, [pid], branch))[0]
    cur = await conn.execute("""
        SELECT p.description, p.unit_of_measure, p.weight_kg::float8 AS weight_kg, p.specs
        FROM products p WHERE p.id = %s""", (pid,))
    extra = await cur.fetchone()
    _, tiers = await price_items(conn, registry, [(pid, 1), (pid, 10), (pid, 25)], branch["id"])
    return {**card, **extra,
            "price_tiers": [{"min_quantity": t["quantity"], "unit_price_kes": t["unit_price_kes"]} for t in tiers],
            "stock_by_branch": await product_stock(conn, pid),
            "frequently_bought_together": (await recommendations(conn, registry, [pid], 4, branch["id"]))["items"]}


# ----------------------------------------------------------------------------- Fundi Bundler
RECS_SQL = """
WITH rules AS (
    SELECT b.id, b.antecedents, b.consequents, b.confidence, b.lift
    FROM v_active_bundles b WHERE b.antecedents <@ %(ids)s::uuid[]
), candidates AS (
    SELECT x.pid, r.id AS rule_id, r.confidence, r.lift, r.lift * r.confidence AS score
    FROM rules r CROSS JOIN LATERAL unnest(r.consequents) AS x(pid)
    WHERE NOT (x.pid = ANY(%(ids)s::uuid[]))
), best AS (
    SELECT DISTINCT ON (pid) pid, rule_id, confidence, lift, score FROM candidates ORDER BY pid, score DESC
)
SELECT best.pid::text AS product_id, best.confidence, best.lift, best.score,
       (SELECT string_agg(p.name, ' + ' ORDER BY p.name)
          FROM association_rules ar CROSS JOIN LATERAL unnest(ar.antecedents) a(pid) JOIN products p ON p.id = a.pid
         WHERE ar.id = best.rule_id) AS because
FROM best JOIN products p ON p.id = best.pid AND p.is_active
ORDER BY best.score DESC
LIMIT %(limit)s
"""


async def recommendations(conn: AsyncConnection, registry: ModelRegistry, product_ids: list[str], limit: int,
                          branch_id: int | None) -> dict[str, Any]:
    branch = await get_branch(conn, branch_id)
    picks: list[dict[str, Any]] = []
    if product_ids:
        cur = await conn.execute(RECS_SQL, {"ids": product_ids, "limit": limit})
        for r in await cur.fetchall():
            picks.append({"product_id": r["product_id"], "source": "fundi_bundler",
                          "reason": f"Fundis who bought {r['because']} also bought this",
                          "confidence": round(r["confidence"], 3), "lift": round(r["lift"], 2)})
    if len(picks) < limit:      # top up with best sellers from the same shelf (or overall trending)
        exclude = list(product_ids) + [p["product_id"] for p in picks]
        cur = await conn.execute(f"""
            WITH {POPULARITY_CTE}
            SELECT s.product_id::text AS product_id, s.segment_label
            FROM v_active_segments s LEFT JOIN pop ON pop.product_id = s.product_id
            WHERE NOT (s.product_id = ANY(%(exclude)s::uuid[]))
              AND (cardinality(%(ids)s::uuid[]) = 0 OR s.segment_label IN (
                   SELECT segment_label FROM v_active_segments WHERE product_id = ANY(%(ids)s::uuid[])))
            ORDER BY coalesce(pop.units, 0) DESC LIMIT %(n)s""",
                                 {"exclude": exclude, "ids": product_ids, "n": limit - len(picks)})
        for r in await cur.fetchall():
            picks.append({"product_id": r["product_id"], "source": "segment_popularity",
                          "reason": f"Popular in {r['segment_label']}", "confidence": None, "lift": None})
    cards = {c["id"]: c for c in await product_cards(conn, registry, [p["product_id"] for p in picks], branch)}
    items = [{**cards[p["product_id"]], "recommendation": {k: v for k, v in p.items() if k != "product_id"}}
             for p in picks if p["product_id"] in cards]
    bundle_total = sum(i["price_kes"] for i in items[:3])
    return {"items": items, "bundle_total_kes": bundle_total}
