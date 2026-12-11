"""Online fraud scoring for a single order, mirroring ml.features.build_fraud_features exactly.

Two checkpoints:
  * pre_payment  - before the STK push. No payment has happened yet, so we score the order as if the
                   payment goes through cleanly on the first attempt from `payer_phone`. If even that
                   best case is above the block threshold, we hold the order and never send the STK push.
  * post_payment - when the payment callback lands. Uses the real attempt history (failures, multiple
                   payers, phone velocity), which is exactly what the model was trained on. Above the
                   review threshold the order is held before stock leaves the shelf.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

import pandas as pd
from psycopg import AsyncConnection

from ml.features import derive_fraud

from ..registry import ModelRegistry
from .common import log_prediction

ORDER_SQL = """
SELECT o.id::text AS order_id, o.placed_at, o.channel::text AS channel,
       o.subtotal_kes::float8 AS subtotal_kes, o.discount_kes::float8 AS discount_kes,
       o.total_kes::float8 AS total_kes, o.total_weight_kg::float8 AS total_weight_kg,
       o.ip_geo_lat, o.ip_geo_lng, o.device_fingerprint, o.delivery_sub_county_id,
       cu.created_at AS customer_created_at, cu.kind::text AS customer_kind,
       (cu.email IS NOT NULL)::int AS has_email, cu.phone_e164 AS customer_phone,
       coalesce(ca.lat, dsc.centroid_lat, b.lat) AS dest_lat,
       coalesce(ca.lng, dsc.centroid_lng, b.lng) AS dest_lng,
       dsc.county_id AS dest_county_id, home.county_id AS home_county_id,
       li.line_count, li.unit_count, li.max_unit_price, li.high_value_share,
       (SELECT count(*) FROM orders o2
         WHERE o2.customer_id = o.customer_id AND o2.placed_at < o.placed_at)::int AS prior_orders,
       (SELECT avg(o2.total_kes) FROM orders o2
         WHERE o2.customer_id = o.customer_id AND o2.placed_at < o.placed_at)::float8 AS prior_mean_total,
       CASE WHEN o.device_fingerprint IS NULL THEN 1
            ELSE (SELECT count(DISTINCT o3.customer_id) FROM orders o3
                   WHERE o3.device_fingerprint = o.device_fingerprint AND o3.placed_at <= o.placed_at) END
           AS device_customers
FROM orders o
JOIN customers cu ON cu.id = o.customer_id
JOIN branches b   ON b.id = o.fulfillment_branch_id
LEFT JOIN customer_addresses ca ON ca.id = o.delivery_address_id
LEFT JOIN sub_counties dsc      ON dsc.id = o.delivery_sub_county_id
LEFT JOIN sub_counties home     ON home.id = cu.default_sub_county_id
JOIN LATERAL (
    SELECT count(*)::int AS line_count, coalesce(sum(quantity), 0)::int AS unit_count,
           coalesce(max(unit_price_kes), 0)::float8 AS max_unit_price,
           coalesce(sum(line_total_kes) FILTER (WHERE unit_price_kes >= 5000)
                    / nullif(sum(line_total_kes), 0), 0)::float8 AS high_value_share
    FROM order_items WHERE order_id = o.id) li ON true
WHERE o.id = %(order_id)s
"""

PAYMENTS_SQL = """
SELECT count(*)::int AS payment_attempts,
       count(*) FILTER (WHERE p.status IN ('failed', 'timeout', 'cancelled'))::int AS failed_attempts,
       count(DISTINCT p.payer_phone_e164)::int AS distinct_payers,
       coalesce(max(CASE WHEN p.payer_phone_e164 IS NOT NULL AND p.payer_phone_e164 <> %(customer_phone)s
                         THEN 1 ELSE 0 END), 0)::int AS payer_mismatch,
       (array_agg(p.method::text ORDER BY p.initiated_at))[1] AS payment_method,
       coalesce(max(v.attempts_24h), 0)::int AS phone_attempts_24h,
       coalesce(max(v.attempts_7d), 0)::int AS phone_attempts_7d
FROM payments p
LEFT JOIN LATERAL (
    SELECT count(*) FILTER (WHERE q.initiated_at > p.initiated_at - interval '24 hours') AS attempts_24h,
           count(*) AS attempts_7d
    FROM payments q
    WHERE q.payer_phone_e164 = p.payer_phone_e164
      AND q.initiated_at >  p.initiated_at - interval '7 days'
      AND q.initiated_at <= p.initiated_at) v ON true
WHERE p.order_id = %(order_id)s
"""

PHONE_VELOCITY_SQL = """
SELECT count(*) FILTER (WHERE initiated_at > now() - interval '24 hours')::int AS attempts_24h,
       count(*)::int AS attempts_7d
FROM payments WHERE payer_phone_e164 = %(phone)s AND initiated_at > now() - interval '7 days'
"""


@dataclass(frozen=True)
class FraudResult:
    probability: float | None
    decision: Literal["allow", "review", "block"]
    model_id: int | None
    stage: str
    review_threshold: float | None
    block_threshold: float | None


async def order_features(conn: AsyncConnection, order_id: str, stage: Literal["pre_payment", "post_payment"],
                         payer_phone: str | None = None, payment_method: str = "mpesa_stk") -> pd.DataFrame:
    cur = await conn.execute(ORDER_SQL, {"order_id": order_id})
    row = await cur.fetchone()
    if row is None:
        raise LookupError(order_id)
    if stage == "post_payment":
        cur = await conn.execute(PAYMENTS_SQL, {"order_id": order_id, "customer_phone": row["customer_phone"]})
        pay = await cur.fetchone()
        pay["payment_method"] = pay["payment_method"] or "none"
    else:
        payer = payer_phone or row["customer_phone"]
        cur = await conn.execute(PHONE_VELOCITY_SQL, {"phone": payer})
        velocity = await cur.fetchone()
        pay = {"payment_attempts": 1, "failed_attempts": 0, "distinct_payers": 1,
               "payer_mismatch": int(payer != row["customer_phone"]), "payment_method": payment_method,
               "phone_attempts_24h": velocity["attempts_24h"] + 1, "phone_attempts_7d": velocity["attempts_7d"] + 1}
    frame = pd.DataFrame([{**row, **pay}])
    for col in ("placed_at", "customer_created_at"):
        frame[col] = pd.to_datetime(frame[col], utc=True)
    for col in ("ip_geo_lat", "ip_geo_lng", "dest_lat", "dest_lng", "dest_county_id", "home_county_id",
                "delivery_sub_county_id", "prior_mean_total"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce").astype(float)
    return derive_fraud(frame)


async def score_order(conn: AsyncConnection, registry: ModelRegistry, order_id: str,
                      stage: Literal["pre_payment", "post_payment"], payer_phone: str | None = None,
                      payment_method: str = "mpesa_stk") -> FraudResult:
    model = registry.get("fraud")
    if model is None:
        return FraudResult(None, "allow", None, stage, None, None)
    frame = await order_features(conn, order_id, stage, payer_phone, payment_method)
    proba, classes = await registry.predict_proba("fraud", frame)
    p = float(proba[0][classes.index("1")])
    review = float(model.payload.get("review_threshold", 0.5))
    block = float(model.payload.get("block_threshold", max(0.98, review)))
    decision = "block" if p >= block else "review" if p >= review else "allow"
    result = FraudResult(round(p, 4), decision, model.model_id, stage, review, block)
    await conn.execute("UPDATE orders SET fraud_score = %s, fraud_model_id = %s WHERE id = %s",
                       (result.probability, model.model_id, order_id))
    signals = {k: _plain(frame.iloc[0][k]) for k in ("is_new_account", "ip_far_from_destination", "payer_mismatch",
                                                      "failed_attempts", "phone_attempts_24h", "device_customers",
                                                      "is_night", "amount_vs_history")}
    await log_prediction(conn, model.model_id, "order", order_id, result.probability,
                         {"stage": stage, "decision": decision, "review_threshold": review,
                          "block_threshold": block, "signals": signals})
    return result


def _plain(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value.item() if hasattr(value, "item") else value))
    except (TypeError, ValueError):
        return str(value)
