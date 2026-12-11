"""Online delivery-cost quoting: route features -> shared derive_delivery() -> GradientBoosting cost."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import pandas as pd
from psycopg import AsyncConnection

from ml.features import derive_delivery
from ml.rules import estimate_road_km, haversine_km, round_up_fee, vehicle_class

from ..errors import ApiError
from ..registry import ModelRegistry
from ..settings import settings
from .common import local_now
from .pricing import latest_diesel

HISTORY_SQL = """
SELECT avg(extract(epoch FROM delivered_at - dispatched_at) / 3600)::float8 AS transit_hours,
       avg(actual_cost_kes / greatest(distance_km, 1))::float8               AS cost_per_km,
       count(*)::int                                                         AS deliveries
FROM deliveries
WHERE actual_cost_kes IS NOT NULL AND dispatched_at IS NOT NULL AND delivered_at IS NOT NULL
  AND (%(dest)s::int IS NULL OR destination_sub_county_id = %(dest)s::int)
"""


async def get_sub_county(conn: AsyncConnection, sub_county_id: int) -> dict[str, Any]:
    cur = await conn.execute("""
        SELECT sc.id, sc.name, sc.county_id, c.name AS county_name, c.region, sc.centroid_lat, sc.centroid_lng,
               sc.is_urban, sc.road_access_idx::float8 AS road_access_idx
        FROM sub_counties sc JOIN counties c ON c.id = sc.county_id WHERE sc.id = %s""", (sub_county_id,))
    row = await cur.fetchone()
    if row is None:
        raise ApiError(404, "not_found", "Delivery area (sub-county) not found")
    return row


async def branches_by_distance(conn: AsyncConnection, lat: float, lng: float) -> list[dict[str, Any]]:
    cur = await conn.execute("SELECT * FROM branches WHERE is_active")
    branches = await cur.fetchall()
    return sorted(branches, key=lambda b: haversine_km(lat, lng, b["lat"], b["lng"]))


async def quote_delivery(conn: AsyncConnection, registry: ModelRegistry, sub_county_id: int,
                         lat: float | None, lng: float | None, lines: list[dict[str, Any]],
                         branch: dict[str, Any] | None = None) -> dict[str, Any]:
    """lines need quantity, weight_kg and volume_cm3. Branch defaults to the nearest active branch."""
    sc = await get_sub_county(conn, sub_county_id)
    dest_lat = lat if lat is not None else sc["centroid_lat"]
    dest_lng = lng if lng is not None else sc["centroid_lng"]
    if branch is None:
        branch = (await branches_by_distance(conn, dest_lat, dest_lng))[0]

    weight = sum(l["quantity"] * l["weight_kg"] for l in lines)
    volume = sum(l["quantity"] * l["volume_cm3"] for l in lines)
    distance = estimate_road_km(branch["lat"], branch["lng"], dest_lat, dest_lng, sc["road_access_idx"])
    vehicle = vehicle_class(weight, volume, distance)

    cur = await conn.execute(HISTORY_SQL, {"dest": sc["id"]})
    hist = await cur.fetchone()
    if not hist["deliveries"]:
        cur = await conn.execute(HISTORY_SQL, {"dest": None})
        hist = {**(await cur.fetchone()), "deliveries": 0}
    transit = hist["transit_hours"] or distance / 30.0
    cost_per_km = hist["cost_per_km"] or 60.0

    dispatch_local = (local_now() + timedelta(hours=settings.dispatch_lead_hours)).replace(tzinfo=None)
    frame = pd.DataFrame([{
        "distance_km": distance, "package_weight_kg": max(weight, 0.01), "package_volume_cm3": max(volume, 1.0),
        "is_urban": sc["is_urban"], "road_access_idx": sc["road_access_idx"],
        "diesel_kes_per_l": await latest_diesel(conn), "line_count": len(lines),
        "unit_count": sum(l["quantity"] for l in lines), "hist_transit_hours_dest": transit,
        "hist_cost_per_km_dest": cost_per_km, "hist_deliveries_dest": hist["deliveries"],
        "dispatch_local": pd.Timestamp(dispatch_local), "vehicle_class": vehicle, "region": sc["region"],
        "origin_branch": branch["code"],
    }])
    frame["dispatch_local"] = frame["dispatch_local"].astype("datetime64[ns]")
    derive_delivery(frame)

    model = registry.get("delivery_cost")
    predicted = await registry.predict("delivery_cost", frame)
    cost = float(predicted[0]) if predicted is not None else 150.0 + cost_per_km * distance
    cost = max(cost, 100.0)
    eta = settings.dispatch_lead_hours + transit
    return {
        "origin_branch_id": branch["id"], "origin_branch_name": branch["name"],
        "destination_sub_county_id": sc["id"], "destination_name": f"{sc['name']}, {sc['county_name']}",
        "distance_km": round(distance, 1), "package_weight_kg": round(weight, 2),
        "package_volume_l": round(volume / 1000, 1), "vehicle_class": vehicle,
        "estimated_cost_kes": round(cost, 2), "fee_kes": round_up_fee(cost * settings.delivery_margin),
        "eta_hours": round(eta, 1), "eta_text": eta_text(eta),
        "delivery_model_id": model.model_id if model else None,
        "_dest": {"lat": dest_lat, "lng": dest_lng, "county_id": sc["county_id"]},
    }


def eta_text(hours: float) -> str:
    if hours <= 4:
        return "Delivered within 4 hours"
    if hours <= 10:
        return "Delivered today"
    if hours <= 30:
        return "Delivered by tomorrow"
    return f"Delivered in about {round(hours / 24)} days"
