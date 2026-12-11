"""Service-request intake with ML lead scoring for dispatch priority."""
from __future__ import annotations

from typing import Any

import pandas as pd
from psycopg import AsyncConnection

from ml.features import derive_lead

from ..registry import ModelRegistry
from ..schemas import LeadRequest
from .common import log_prediction
from .delivery import branches_by_distance, get_sub_county
from .whatsapp import lead_message, wa_link

SLA = {"high": "A technician will call you within 30 minutes",
       "medium": "We will call you within 4 hours",
       "low": "We will call you by the next business day"}


async def create_lead(conn: AsyncConnection, registry: ModelRegistry, req: LeadRequest) -> dict[str, Any]:
    sc = await get_sub_county(conn, req.sub_county_id)
    async with conn.transaction():
        cur = await conn.execute("""
            SELECT c.id::text AS id, c.kind::text AS kind,
                   (SELECT count(*) FROM orders o WHERE o.customer_id = c.id AND o.status <> 'cancelled')::int AS n,
                   (SELECT coalesce(sum(o.total_kes), 0) FROM orders o
                     WHERE o.customer_id = c.id AND o.status <> 'cancelled')::float8 AS spend
            FROM customers c WHERE c.phone_e164 = %s""", (req.contact_phone,))
        customer = await cur.fetchone()
        cur = await conn.execute("""
            INSERT INTO quote_requests (customer_id, contact_name, contact_phone_e164, sub_county_id, service_type,
                                        description, estimated_budget_kes, channel, attachments_count)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id::text AS id, created_at""",
                                 (customer["id"] if customer else None, req.contact_name, req.contact_phone,
                                  req.sub_county_id, req.service_type, req.description, req.estimated_budget_kes,
                                  req.channel, req.attachments_count))
        lead = await cur.fetchone()

        frame = pd.DataFrame([{
            "service_type": req.service_type, "description": req.description,
            "estimated_budget_kes": req.estimated_budget_kes, "channel": req.channel,
            "attachments_count": req.attachments_count, "is_urban": sc["is_urban"], "region": sc["region"],
            "customer_kind": customer["kind"] if customer else "anonymous",
            "prior_orders": customer["n"] if customer else 0, "prior_spend": customer["spend"] if customer else 0.0,
            "created_at": pd.Timestamp(lead["created_at"]),
        }])
        frame["estimated_budget_kes"] = pd.to_numeric(frame["estimated_budget_kes"]).astype(float)
        frame["created_at"] = pd.to_datetime(frame["created_at"], utc=True)
        derive_lead(frame)

        model = registry.get("lead_scoring")
        scored = await registry.predict_proba("lead_scoring", frame)
        priority, probabilities = None, None
        if scored is not None:
            proba, classes = scored
            probabilities = {c: round(float(p), 4) for c, p in zip(classes, proba[0])}
            priority = max(probabilities, key=probabilities.get)
            urgency = probabilities.get("high", 0) + 0.5 * probabilities.get("medium", 0)
            await conn.execute("""
                UPDATE quote_requests SET predicted_priority = %s, priority_score = %s, scoring_model_id = %s
                WHERE id = %s""", (priority, round(urgency, 4), model.model_id, lead["id"]))
            await log_prediction(conn, model.model_id, "quote_request", lead["id"], urgency,
                                 {"priority": priority, "probabilities": probabilities})

    branch = (await branches_by_distance(conn, sc["centroid_lat"], sc["centroid_lng"]))[0]
    message = lead_message({"service_type": req.service_type, "lead_id": lead["id"], "description": req.description})
    return {"lead_id": lead["id"], "predicted_priority": priority, "priority_probabilities": probabilities,
            "response_sla": SLA.get(priority or "medium"), "whatsapp_url": wa_link(branch["whatsapp_e164"], message),
            "scoring_model_id": model.model_id if model else None}
