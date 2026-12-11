"""Operator analytics (X-Admin-Key): commerce KPIs, ML pipeline health, Fundi Bundler rules, segments.

Every endpoint takes the same scope - `days` (window ending today, East Africa Time) and an optional
`branch_id` - so the dashboard's single filter row drives all charts consistently.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, Query

from ..deps import Conn, require_admin

router = APIRouter(prefix="/api/admin/analytics", tags=["analytics"], dependencies=[Depends(require_admin)])

REALISED = "('paid', 'processing', 'dispatched', 'delivered')"
WINDOW_START = """((((now() AT TIME ZONE 'Africa/Nairobi')::date - (%(days)s::int - 1 + %(offset)s::int))::timestamp)
                   AT TIME ZONE 'Africa/Nairobi')"""
WINDOW_STOP = """((((now() AT TIME ZONE 'Africa/Nairobi')::date + 1 - %(offset)s::int)::timestamp)
                  AT TIME ZONE 'Africa/Nairobi')"""
BRANCH = "(%(branch)s::int IS NULL OR o.fulfillment_branch_id = %(branch)s::int)"

Days = Query(30, ge=1, le=365)


def _scope(days: int, branch_id: int | None, offset: int = 0) -> dict[str, Any]:
    return {"days": days, "branch": branch_id, "offset": offset}


async def _kpis(conn, days: int, branch_id: int | None, offset: int) -> dict[str, Any]:
    params = _scope(days, branch_id, offset)
    cur = await conn.execute(f"""
        SELECT count(*)::int AS orders,
               count(*) FILTER (WHERE o.status IN {REALISED})::int AS paid_orders,
               coalesce(sum(o.total_kes) FILTER (WHERE o.status IN {REALISED}), 0)::float8 AS revenue,
               count(*) FILTER (WHERE o.status = 'held_for_review')::int AS held,
               count(*) FILTER (WHERE o.status = 'cancelled')::int AS cancelled,
               coalesce(avg(o.delivery_fee_kes) FILTER (WHERE o.delivery_sub_county_id IS NOT NULL), 0)::float8 AS avg_delivery_fee
        FROM orders o
        WHERE o.placed_at >= {WINDOW_START} AND o.placed_at < {WINDOW_STOP} AND {BRANCH}""", params)
    k = await cur.fetchone()
    cur = await conn.execute(f"""
        SELECT count(*) FILTER (WHERE p.status = 'success')::int AS ok,
               count(*) FILTER (WHERE p.status IN ('success', 'failed', 'cancelled', 'timeout'))::int AS settled
        FROM payments p JOIN orders o ON o.id = p.order_id
        WHERE p.initiated_at >= {WINDOW_START} AND p.initiated_at < {WINDOW_STOP} AND {BRANCH}""", params)
    pay = await cur.fetchone()
    k["aov"] = k["revenue"] / k["paid_orders"] if k["paid_orders"] else 0.0
    k["payment_success_rate"] = pay["ok"] / pay["settled"] if pay["settled"] else None
    return k


@router.get("/overview", summary="KPIs with previous-period deltas, daily series, mix and top products")
async def overview(conn: Conn, days: int = Days, branch_id: int | None = None):
    current = await _kpis(conn, days, branch_id, 0)
    previous = await _kpis(conn, days, branch_id, days)
    params = _scope(days, branch_id)
    cur = await conn.execute(f"""
        SELECT d::date AS day, coalesce(x.orders, 0)::int AS orders, coalesce(x.revenue, 0)::float8 AS revenue
        FROM generate_series((now() AT TIME ZONE 'Africa/Nairobi')::date - (%(days)s::int - 1),
                             (now() AT TIME ZONE 'Africa/Nairobi')::date, interval '1 day') d
        LEFT JOIN (
            SELECT (o.placed_at AT TIME ZONE 'Africa/Nairobi')::date AS day, count(*) AS orders,
                   sum(o.total_kes) FILTER (WHERE o.status IN {REALISED}) AS revenue
            FROM orders o
            WHERE o.placed_at >= {WINDOW_START} AND o.placed_at < {WINDOW_STOP} AND {BRANCH}
            GROUP BY 1) x ON x.day = d::date
        ORDER BY 1""", params)
    daily = await cur.fetchall()
    cur = await conn.execute(f"""
        SELECT p.status::text AS status, count(*)::int AS n
        FROM payments p JOIN orders o ON o.id = p.order_id
        WHERE p.initiated_at >= {WINDOW_START} AND p.initiated_at < {WINDOW_STOP} AND {BRANCH}
        GROUP BY 1""", params)
    payment_outcomes = {r["status"]: r["n"] for r in await cur.fetchall()}
    cur = await conn.execute(f"""
        SELECT o.channel::text AS channel, count(*)::int AS orders,
               coalesce(sum(o.total_kes) FILTER (WHERE o.status IN {REALISED}), 0)::float8 AS revenue
        FROM orders o WHERE o.placed_at >= {WINDOW_START} AND o.placed_at < {WINDOW_STOP} AND {BRANCH}
        GROUP BY 1 ORDER BY 2 DESC""", params)
    channels = await cur.fetchall()
    cur = await conn.execute(f"""
        SELECT p.sku, p.name, sum(oi.quantity)::int AS units, sum(oi.line_total_kes)::float8 AS revenue
        FROM order_items oi JOIN orders o ON o.id = oi.order_id JOIN products p ON p.id = oi.product_id
        WHERE o.status IN {REALISED} AND o.placed_at >= {WINDOW_START} AND o.placed_at < {WINDOW_STOP} AND {BRANCH}
        GROUP BY p.sku, p.name ORDER BY revenue DESC LIMIT 8""", params)
    top_products = await cur.fetchall()
    cur = await conn.execute(f"""
        SELECT count(*)::int AS leads,
               count(*) FILTER (WHERE coalesce(q.predicted_priority, q.priority) = 'high')::int AS high
        FROM quote_requests q
        WHERE q.created_at >= {WINDOW_START} AND q.created_at < {WINDOW_STOP}""", params)
    leads = await cur.fetchone()
    return {"scope": {"days": days, "branch_id": branch_id}, "kpis": current, "previous": previous, "daily": daily,
            "payment_outcomes": payment_outcomes, "channels": channels, "top_products": top_products, "leads": leads}


HEADLINE_METRICS = {
    "delivery_cost": [("r2", "R²"), ("mae_kes", "MAE (KES)"), ("baseline_mae_kes_vehicle_median", "Baseline MAE")],
    "dynamic_pricing": [("r2", "R²"), ("mae_kes_per_unit", "MAE (KES/unit)"),
                        ("baseline_mae_multiplier_flat_price", "Baseline MAE (×)")],
    "fraud": [("roc_auc", "ROC AUC"), ("pr_auc", "PR AUC"), ("recall_at_threshold", "Recall"),
              ("precision_at_threshold", "Precision")],
    "lead_scoring": [("accuracy", "Accuracy"), ("macro_f1", "Macro F1"), ("baseline_accuracy_majority", "Baseline acc.")],
    "fundi_bundler": [("rules", "Rules"), ("median_lift", "Median lift"), ("baskets", "Baskets")],
    "product_segments": [("k", "Clusters"), ("silhouette", "Silhouette")],
}


@router.get("/ml", summary="Model registry, pipeline runs, inference volume and fraud-score distribution")
async def ml(conn: Conn, days: int = Days, branch_id: int | None = None):
    params = _scope(days, branch_id)
    cur = await conn.execute("""
        SELECT id, name, task::text AS task, version, algorithm, training_rows, is_active, trained_at, metrics
        FROM ml_models ORDER BY name, trained_at""")
    rows = await cur.fetchall()
    models: dict[str, dict[str, Any]] = {}
    for r in rows:
        spec = HEADLINE_METRICS.get(r["name"], [])
        entry = models.setdefault(r["name"], {"name": r["name"], "task": r["task"], "versions": []})
        version = {"id": r["id"], "version": r["version"], "algorithm": r["algorithm"],
                   "training_rows": r["training_rows"], "is_active": r["is_active"], "trained_at": r["trained_at"],
                   "headline": [{"key": k, "label": label, "value": r["metrics"].get(k)} for k, label in spec]}
        entry["versions"].append(version)
        if r["is_active"]:
            entry["active"] = version
            entry["review_threshold"] = r["metrics"].get("review_threshold")
            entry["top_features"] = r["metrics"].get("top_features") or r["metrics"].get("top_coefficients")
    cur = await conn.execute("""
        SELECT id, stage, status, rows_processed, started_at, finished_at,
               extract(epoch FROM coalesce(finished_at, now()) - started_at)::float8 AS seconds,
               details->>'error' AS error
        FROM ml_pipeline_runs ORDER BY started_at DESC LIMIT 40""")
    runs = await cur.fetchall()
    cur = await conn.execute(f"""
        SELECT m.name, count(*)::int AS predictions
        FROM ml_predictions mp JOIN ml_models m ON m.id = mp.model_id
        WHERE mp.created_at >= {WINDOW_START} AND mp.created_at < {WINDOW_STOP}
        GROUP BY m.name ORDER BY 2 DESC""", params)
    inference = await cur.fetchall()
    cur = await conn.execute(f"""
        SELECT least(floor(o.fraud_score * 20), 19)::int AS bin, count(*)::int AS n
        FROM orders o
        WHERE o.fraud_score IS NOT NULL AND o.placed_at >= {WINDOW_START} AND o.placed_at < {WINDOW_STOP} AND {BRANCH}
        GROUP BY 1""", params)
    bins = {r["bin"]: r["n"] for r in await cur.fetchall()}
    cur = await conn.execute(f"""
        SELECT mp.output->>'stage' AS stage, mp.output->>'decision' AS decision, count(*)::int AS n
        FROM ml_predictions mp JOIN ml_models m ON m.id = mp.model_id AND m.name = 'fraud'
        WHERE mp.created_at >= {WINDOW_START} AND mp.created_at < {WINDOW_STOP}
        GROUP BY 1, 2 ORDER BY 1, 2""", params)
    decisions = await cur.fetchall()
    return {"scope": {"days": days, "branch_id": branch_id},
            "models": sorted(models.values(), key=lambda m: m["name"]), "runs": runs, "inference": inference,
            "fraud_histogram": [{"from": i / 20, "to": (i + 1) / 20, "n": bins.get(i, 0)} for i in range(20)],
            "fraud_decisions": decisions}


def _like_literal(q: str | None) -> str | None:
    """Escape LIKE metacharacters so a search for '50%' or 'PPR_20' matches literally."""
    q = (q or "").strip()
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") if q else None


@router.get("/rules", summary="Active Fundi Bundler association rules with product names")
async def rules(conn: Conn, q: str | None = Query(None, max_length=80), min_lift: float = Query(1.0, ge=0),
                sort: Literal["lift", "confidence", "support"] = "lift", limit: int = Query(150, ge=1, le=1000)):
    cur = await conn.execute(f"""
        WITH r AS (
            SELECT ar.id, ar.support, ar.confidence, ar.lift, ar.leverage,
                   (SELECT array_agg(p.name ORDER BY p.name) FROM unnest(ar.antecedents) a(pid)
                      JOIN products p ON p.id = a.pid) AS if_names,
                   (SELECT array_agg(p.name ORDER BY p.name) FROM unnest(ar.consequents) c(pid)
                      JOIN products p ON p.id = c.pid) AS then_names
            FROM association_rules ar JOIN ml_models m ON m.id = ar.model_id AND m.is_active
            WHERE ar.lift >= %(min_lift)s)
        SELECT *, count(*) OVER () AS total FROM r
        WHERE %(q)s::text IS NULL
           OR array_to_string(if_names || then_names, ' ') ILIKE '%%' || %(q)s::text || '%%'
        ORDER BY {sort} DESC LIMIT %(limit)s""", {"min_lift": min_lift, "q": _like_literal(q), "limit": limit})
    rows = await cur.fetchall()
    cur = await conn.execute("""
        SELECT m.version, m.trained_at, m.metrics->>'baskets' AS baskets, count(ar.id)::int AS rules
        FROM ml_models m LEFT JOIN association_rules ar ON ar.model_id = m.id
        WHERE m.name = 'fundi_bundler' AND m.is_active GROUP BY m.id""")
    model = await cur.fetchone()
    return {"model": model, "total": rows[0]["total"] if rows else 0,
            "rules": [{k: v for k, v in r.items() if k != "total"} for r in rows]}


@router.get("/segments", summary="Active K-Means product segments with clustering features")
async def segments(conn: Conn):
    cur = await conn.execute("""
        SELECT p.sku, p.name, s.segment_label, s.cluster_id, s.centroid_distance, s.features
        FROM product_segments s JOIN ml_models m ON m.id = s.model_id AND m.is_active
        JOIN products p ON p.id = s.product_id ORDER BY s.segment_label, p.name""")
    return await cur.fetchall()
