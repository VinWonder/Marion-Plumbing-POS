"""Business rules shared by the data generator, training pipeline and API (single source of truth)."""
from __future__ import annotations

import math

ROAD_WINDING_FACTOR = 1.25      # straight-line km -> road km before road-quality adjustment
LOADING_OVERHEAD_KM = 1.0       # yard exit / last-metre access


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat, dlng = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(a))


def estimate_road_km(lat1: float, lng1: float, lat2: float, lng2: float, road_access_idx: float) -> float:
    return haversine_km(lat1, lng1, lat2, lng2) * ROAD_WINDING_FACTOR * road_access_idx + LOADING_OVERHEAD_KM


def vehicle_class(weight_kg: float, volume_cm3: float, distance_km: float) -> str:
    if weight_kg <= 25 and volume_cm3 <= 60_000:
        return "motorbike"
    if weight_kg <= 250 and distance_km <= 25:
        return "tuktuk"
    if weight_kg <= 1500:
        return "pickup"
    return "lorry"


def price_step(base_price_kes: float) -> int:
    """Shelf prices end in 5 below KES 2,000 and in 50 above."""
    return 5 if base_price_kes < 2000 else 50


def round_shelf_price(price_kes: float, base_price_kes: float) -> float:
    step = price_step(base_price_kes)
    return float(max(step, round(price_kes / step) * step))


def round_up_fee(fee_kes: float, step: int = 10) -> float:
    return float(math.ceil(fee_kes / step) * step)
