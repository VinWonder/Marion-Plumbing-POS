"""Feature engineering for the four ML tasks.

Every builder returns a DataFrame plus a FeatureSpec describing which columns are model inputs.
Historical aggregates (transit times, demand, velocity, customer history) only use information
available strictly before the row's own timestamp, so the same code is valid for training and
for point-in-time inference in Phase 2.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from .config import settings
from .db import read_sql

LOCAL_OFFSET = pd.Timedelta(hours=3)  # East Africa Time (no DST)


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    numeric: list[str]
    categorical: list[str] = field(default_factory=list)
    target: str | None = None
    time_col: str | None = None
    id_col: str | None = None

    @property
    def inputs(self) -> list[str]:
        return self.numeric + self.categorical


# ----------------------------------------------------------------------------- helpers
def to_local_naive(series: pd.Series) -> pd.Series:
    """tz-aware UTC timestamps -> naive East Africa Time."""
    s = pd.to_datetime(series, utc=True)
    return (s.dt.tz_localize(None) + LOCAL_OFFSET).astype("datetime64[ns]")


def haversine_np(lat1, lng1, lat2, lng2) -> np.ndarray:
    lat1, lng1, lat2, lng2 = (np.radians(np.asarray(x, dtype=float)) for x in (lat1, lng1, lat2, lng2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lng2 - lng1) / 2) ** 2
    return 2 * 6371.0088 * np.arcsin(np.sqrt(a))


def cyclical(values: pd.Series, period: int) -> tuple[pd.Series, pd.Series]:
    angle = 2 * np.pi * values.astype(float) / period
    return np.sin(angle), np.cos(angle)


def prior_group_mean(df: pd.DataFrame, group_col: str, value_col: str) -> pd.Series:
    """Mean of value_col over earlier rows in the same group (df must be time-sorted)."""
    return df.groupby(group_col)[value_col].transform(lambda s: s.shift(1).expanding().mean())


def rolling_count(times: np.ndarray, window: float) -> np.ndarray:
    """For sorted timestamps (any numeric unit), number of events in (t - window, t] for each t."""
    left = np.searchsorted(times, times - window, side="right")
    return np.arange(len(times)) - left + 1


def trailing_daily_sums(events: pd.DataFrame, key: str, day_col: str, value_col: str,
                        windows: tuple[int, ...], prefix: str, keys: list[str],
                        start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """Per key and day, sums of value_col over the previous N days (excluding the day itself)."""
    index = pd.MultiIndex.from_product([keys, pd.date_range(start, end, freq="D")], names=[key, day_col])
    daily = events.groupby([key, day_col])[value_col].sum().reindex(index, fill_value=0).astype(float)
    out = pd.DataFrame(index=index)
    grouped = daily.groupby(level=0)
    for w in windows:
        out[f"{prefix}_{w}d"] = grouped.transform(lambda s, w=w: s.shift(1).rolling(w, min_periods=1).sum()).fillna(0)
    return out.reset_index()


# ----------------------------------------------------------------------------- 1a. delivery cost regression
DELIVERY_SPEC = FeatureSpec(
    name="delivery_cost",
    numeric=["distance_km", "log_distance", "package_weight_kg", "log_weight", "package_volume_l", "density_kg_per_l",
             "road_access_idx", "is_urban", "diesel_kes_per_l", "fuel_distance_index", "line_count", "unit_count",
             "hist_transit_hours_dest", "hist_cost_per_km_dest", "hist_deliveries_dest", "dispatch_hour",
             "is_weekend", "month_sin", "month_cos"],
    categorical=["vehicle_class", "region", "origin_branch"],
    target="actual_cost_kes", time_col="dispatched_at", id_col="delivery_id",
)


def build_delivery_features() -> tuple[pd.DataFrame, FeatureSpec]:
    df = read_sql("""
        SELECT d.id::text AS delivery_id, d.order_id::text AS order_id, d.dispatched_at, d.delivered_at,
               d.distance_km::float8 AS distance_km, d.package_weight_kg::float8 AS package_weight_kg,
               d.package_volume_cm3::float8 AS package_volume_cm3, d.vehicle_class,
               d.actual_cost_kes::float8 AS actual_cost_kes, d.quoted_fee_kes::float8 AS quoted_fee_kes,
               d.destination_sub_county_id, sc.county_id, c.region, sc.is_urban,
               sc.road_access_idx::float8 AS road_access_idx, b.code AS origin_branch,
               f.diesel_kes_per_l::float8 AS diesel_kes_per_l, li.line_count, li.unit_count
        FROM deliveries d
        JOIN sub_counties sc ON sc.id = d.destination_sub_county_id
        JOIN counties c      ON c.id = sc.county_id
        JOIN branches b      ON b.id = d.origin_branch_id
        LEFT JOIN fuel_price_index f ON f.id = d.fuel_index_id
        JOIN LATERAL (SELECT count(*)::int AS line_count, coalesce(sum(quantity), 0)::int AS unit_count
                      FROM order_items oi WHERE oi.order_id = d.order_id) li ON true
        WHERE d.actual_cost_kes IS NOT NULL AND d.dispatched_at IS NOT NULL AND d.delivered_at IS NOT NULL
        ORDER BY d.dispatched_at
    """, parse_dates=["dispatched_at", "delivered_at"])
    if df.empty:
        return df, DELIVERY_SPEC

    df["transit_hours"] = (df["delivered_at"] - df["dispatched_at"]).dt.total_seconds() / 3600
    df["cost_per_km"] = df["actual_cost_kes"] / df["distance_km"].clip(lower=1)
    df["diesel_kes_per_l"] = df["diesel_kes_per_l"].fillna(df["diesel_kes_per_l"].median())
    df["dispatch_local"] = to_local_naive(df["dispatched_at"])
    derive_delivery(df)

    # Leak-free historical performance to the destination (only deliveries dispatched earlier).
    global_transit = df["transit_hours"].shift(1).expanding().mean()
    global_cpk = df["cost_per_km"].shift(1).expanding().mean()
    df["hist_transit_hours_dest"] = prior_group_mean(df, "destination_sub_county_id", "transit_hours") \
        .fillna(global_transit).fillna(df["transit_hours"].median())
    df["hist_cost_per_km_dest"] = prior_group_mean(df, "destination_sub_county_id", "cost_per_km") \
        .fillna(global_cpk).fillna(df["cost_per_km"].median())
    df["hist_deliveries_dest"] = df.groupby("destination_sub_county_id").cumcount()
    return df, DELIVERY_SPEC


def derive_delivery(df: pd.DataFrame) -> pd.DataFrame:
    """Pure row-level transforms shared by training and serving (mutates and returns df).

    Requires: distance_km, package_weight_kg, package_volume_cm3, is_urban, diesel_kes_per_l,
    dispatch_local (naive East Africa Time).
    """
    df["log_distance"] = np.log1p(df["distance_km"])
    df["log_weight"] = np.log1p(df["package_weight_kg"])
    df["package_volume_l"] = df["package_volume_cm3"] / 1000
    df["density_kg_per_l"] = df["package_weight_kg"] / df["package_volume_l"].clip(lower=0.01)
    df["is_urban"] = df["is_urban"].astype(int)
    df["fuel_distance_index"] = df["distance_km"] * df["diesel_kes_per_l"] / 170.0
    df["dispatch_hour"] = df["dispatch_local"].dt.hour
    df["is_weekend"] = (df["dispatch_local"].dt.day_of_week >= 5).astype(int)
    df["month_sin"], df["month_cos"] = cyclical(df["dispatch_local"].dt.month, 12)
    return df


# ----------------------------------------------------------------------------- 1b. dynamic pricing regression
PRICING_SPEC = FeatureSpec(
    name="dynamic_pricing",
    numeric=["log_base_price", "weight_kg", "quantity", "log_quantity", "is_bulk_order", "stock_at_branch",
             "scarcity_score", "demand_7d", "demand_30d", "demand_momentum", "views_7d", "views_30d",
             "view_momentum", "diesel_kes_per_l", "month_sin", "month_cos", "day_of_week"],
    categorical=["category", "category_group", "customer_kind", "channel", "branch_code"],
    target="price_multiplier", time_col="placed_at", id_col="order_id",
)


def build_pricing_features() -> tuple[pd.DataFrame, FeatureSpec]:
    df = read_sql("""
        SELECT o.id::text AS order_id, o.placed_at, o.fulfillment_branch_id AS branch_id, b.code AS branch_code,
               o.channel::text AS channel, cu.kind::text AS customer_kind, oi.line_no,
               oi.product_id::text AS product_id, oi.quantity, oi.base_price_kes::float8 AS base_price_kes,
               oi.unit_price_kes::float8 AS unit_price_kes, p.weight_kg::float8 AS weight_kg,
               cat.slug AS category, coalesce(parent.slug, cat.slug) AS category_group
        FROM order_items oi
        JOIN orders o      ON o.id = oi.order_id
        JOIN branches b    ON b.id = o.fulfillment_branch_id
        JOIN customers cu  ON cu.id = o.customer_id
        JOIN products p    ON p.id = oi.product_id
        JOIN categories cat ON cat.id = p.category_id
        LEFT JOIN categories parent ON parent.id = cat.parent_id
        LEFT JOIN fraud_labels fl   ON fl.order_id = o.id
        WHERE o.status <> 'cancelled' AND coalesce(fl.is_fraud, false) = false
        ORDER BY o.placed_at, oi.line_no
    """, parse_dates=["placed_at"])
    if df.empty:
        return df, PRICING_SPEC

    df["day"] = to_local_naive(df["placed_at"]).dt.normalize()
    start, end = df["day"].min(), df["day"].max()
    products = sorted(df["product_id"].unique())

    demand = trailing_daily_sums(df, "product_id", "day", "quantity", (7, 30), "demand", products, start, end)
    views = read_sql("""
        SELECT product_id::text AS product_id, occurred_at, 1 AS n
        FROM user_events WHERE kind = 'product_view' AND product_id IS NOT NULL
    """, parse_dates=["occurred_at"])
    views["day"] = to_local_naive(views["occurred_at"]).dt.normalize()
    views = views[views["product_id"].isin(products) & views["day"].between(start, end)]
    view_feats = trailing_daily_sums(views, "product_id", "day", "n", (7, 30), "views", products, start, end)
    df = df.merge(demand, on=["product_id", "day"], how="left").merge(view_feats, on=["product_id", "day"], how="left")

    # Point-in-time stock at the fulfilling branch (latest snapshot on or before the order day).
    snaps = read_sql("""
        SELECT snapshot_date, branch_id, product_id::text AS product_id, quantity_on_hand AS stock_at_branch
        FROM inventory_snapshots
    """, parse_dates=["snapshot_date"])
    snaps["snapshot_date"] = snaps["snapshot_date"].astype("datetime64[ns]")
    snaps = snaps.sort_values("snapshot_date")
    df = df.sort_values("day")
    df = pd.merge_asof(df, snaps, left_on="day", right_on="snapshot_date", by=["product_id", "branch_id"],
                       direction="backward")
    fuel = read_sql("""
        SELECT effective_from, diesel_kes_per_l::float8 AS diesel_kes_per_l
        FROM fuel_price_index WHERE region = 'Nairobi'
    """, parse_dates=["effective_from"])
    fuel["effective_from"] = fuel["effective_from"].astype("datetime64[ns]")
    fuel = fuel.sort_values("effective_from")
    df = pd.merge_asof(df, fuel, left_on="day", right_on="effective_from", direction="backward")
    df = df.sort_values(["placed_at", "line_no"]).reset_index(drop=True)

    df["price_multiplier"] = df["unit_price_kes"] / df["base_price_kes"]
    df["stock_at_branch"] = df["stock_at_branch"].fillna(df["stock_at_branch"].median())
    df["diesel_kes_per_l"] = df["diesel_kes_per_l"].bfill().fillna(170.0)
    derive_pricing(df)
    df = df.drop(columns=["snapshot_date", "effective_from"])
    return df, PRICING_SPEC


def derive_pricing(df: pd.DataFrame) -> pd.DataFrame:
    """Pure row-level transforms shared by training and serving (mutates and returns df).

    Requires: base_price_kes, quantity, stock_at_branch, demand_7d, demand_30d, views_7d, views_30d,
    diesel_kes_per_l, day (naive local date).
    """
    df["log_base_price"] = np.log(df["base_price_kes"])
    df["log_quantity"] = np.log1p(df["quantity"])
    df["is_bulk_order"] = (df["quantity"] >= 10).astype(int)
    df["scarcity_score"] = df["demand_30d"] / (df["stock_at_branch"] + 1)
    df["demand_momentum"] = (df["demand_7d"] * 30 / 7 + 1) / (df["demand_30d"] + 1)
    df["view_momentum"] = (df["views_7d"] * 30 / 7 + 1) / (df["views_30d"] + 1)
    df["month_sin"], df["month_cos"] = cyclical(df["day"].dt.month, 12)
    df["day_of_week"] = df["day"].dt.day_of_week
    return df


# ----------------------------------------------------------------------------- 2a. fraud classification
FRAUD_SPEC = FeatureSpec(
    name="fraud",
    numeric=["log_total", "discount_ratio", "line_count", "log_unit_count", "log_max_unit_price", "high_value_share",
             "log_weight", "log_ip_distance_km", "ip_far_from_destination", "dest_outside_home_county", "is_pickup",
             "log_account_age_hours", "is_new_account", "log_prior_orders", "amount_vs_history",
             "payment_attempts", "failed_attempts", "distinct_payers", "payer_mismatch",
             "phone_attempts_24h", "phone_attempts_7d", "device_customers", "hour_sin", "hour_cos", "is_night",
             "is_weekend", "has_email"],
    categorical=["channel", "customer_kind", "payment_method"],
    target="is_fraud", time_col="placed_at", id_col="order_id",
)

