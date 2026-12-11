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


def build_fraud_features() -> tuple[pd.DataFrame, FeatureSpec]:
    df = read_sql("""
        SELECT o.id::text AS order_id, o.customer_id::text AS customer_id, o.placed_at, o.channel::text AS channel,
               o.subtotal_kes::float8 AS subtotal_kes, o.discount_kes::float8 AS discount_kes,
               o.total_kes::float8 AS total_kes, o.total_weight_kg::float8 AS total_weight_kg,
               o.ip_geo_lat, o.ip_geo_lng, o.device_fingerprint, o.delivery_sub_county_id,
               cu.created_at AS customer_created_at, cu.kind::text AS customer_kind,
               (cu.email IS NOT NULL)::int AS has_email, cu.phone_e164 AS customer_phone,
               coalesce(ca.lat, dsc.centroid_lat, b.lat) AS dest_lat,
               coalesce(ca.lng, dsc.centroid_lng, b.lng) AS dest_lng,
               dsc.county_id AS dest_county_id, home.county_id AS home_county_id,
               li.line_count, li.unit_count, li.max_unit_price, li.high_value_share,
               fl.is_fraud AS label
        FROM orders o
        JOIN customers cu ON cu.id = o.customer_id
        JOIN branches b   ON b.id = o.fulfillment_branch_id
        LEFT JOIN customer_addresses ca ON ca.id = o.delivery_address_id
        LEFT JOIN sub_counties dsc      ON dsc.id = o.delivery_sub_county_id
        LEFT JOIN sub_counties home     ON home.id = cu.default_sub_county_id
        LEFT JOIN fraud_labels fl       ON fl.order_id = o.id
        JOIN LATERAL (
            SELECT count(*)::int AS line_count, coalesce(sum(quantity), 0)::int AS unit_count,
                   coalesce(max(unit_price_kes), 0)::float8 AS max_unit_price,
                   coalesce(sum(line_total_kes) FILTER (WHERE unit_price_kes >= 5000)
                            / nullif(sum(line_total_kes), 0), 0)::float8 AS high_value_share
            FROM order_items WHERE order_id = o.id) li ON true
        ORDER BY o.placed_at
    """, parse_dates=["placed_at", "customer_created_at"])
    if df.empty:
        return df, FRAUD_SPEC

    payments = read_sql("""
        SELECT order_id::text AS order_id, method::text AS method, status::text AS status,
               payer_phone_e164 AS payer, initiated_at
        FROM payments ORDER BY initiated_at
    """, parse_dates=["initiated_at"])
    payments = payments.merge(df[["order_id", "customer_phone"]], on="order_id", how="left")
    payments["failed"] = payments["status"].isin(["failed", "timeout", "cancelled"]).astype(int)
    payments["mismatch"] = (payments["payer"].notna() & (payments["payer"] != payments["customer_phone"])).astype(int)

    # M-Pesa velocity: attempts by the same payer phone across ALL orders within 24h / 7d.
    with_phone = payments[payments["payer"].notna()].sort_values("initiated_at").copy()
    epoch = pd.Timestamp("1970-01-01", tz="UTC")
    with_phone["ts_s"] = (pd.to_datetime(with_phone["initiated_at"], utc=True) - epoch).dt.total_seconds()
    for label, window_s in (("phone_attempts_24h", 86_400.0), ("phone_attempts_7d", 7 * 86_400.0)):
        with_phone[label] = with_phone.groupby("payer")["ts_s"].transform(
            lambda s, w=window_s: rolling_count(s.to_numpy(), w))
    velocity = with_phone.groupby("order_id")[["phone_attempts_24h", "phone_attempts_7d"]].max()

    pay_agg = payments.groupby("order_id").agg(
        payment_attempts=("status", "size"), failed_attempts=("failed", "sum"),
        distinct_payers=("payer", "nunique"), payer_mismatch=("mismatch", "max"),
        payment_method=("method", "first"))
    df = df.merge(pay_agg, on="order_id", how="left").merge(velocity, on="order_id", how="left")
    for col in ("payment_attempts", "failed_attempts", "distinct_payers", "payer_mismatch",
                "phone_attempts_24h", "phone_attempts_7d"):
        df[col] = df[col].fillna(0)
    df["payment_method"] = df["payment_method"].fillna("none")

    # Shared device fingerprints: distinct customers seen on this device up to and including this order.
    df = df.sort_values("placed_at").reset_index(drop=True)
    device = df["device_fingerprint"].fillna("unknown:" + df["customer_id"])
    first_pair = ~pd.DataFrame({"d": device, "c": df["customer_id"]}).duplicated()
    df["device_customers"] = first_pair.astype(int).groupby(device).cumsum()

    # Customer history (strictly prior orders).
    df["prior_orders"] = df.groupby("customer_id").cumcount()
    df["prior_mean_total"] = prior_group_mean(df, "customer_id", "total_kes")
    derive_fraud(df)

    # Labels: explicit labels always count; unlabelled orders are presumed legitimate only once mature.
    cutoff = df["placed_at"].max() - pd.Timedelta(days=settings.fraud_label_maturity_days)
    df = df[df["label"].notna() | (df["placed_at"] <= cutoff)].copy()
    df["is_fraud"] = df["label"].astype("boolean").fillna(False).astype(int)
    return df.drop(columns=["label", "customer_phone"]), FRAUD_SPEC


def derive_fraud(df: pd.DataFrame) -> pd.DataFrame:
    """Pure row-level transforms shared by training and serving (mutates and returns df).

    Requires: placed_at, customer_created_at (tz-aware), total_kes, subtotal_kes, discount_kes, unit_count,
    max_unit_price, total_weight_kg, ip_geo_lat/lng, dest_lat/lng, delivery_sub_county_id, dest_county_id,
    home_county_id, prior_orders, prior_mean_total, plus the payment/device aggregates in FRAUD_SPEC.
    """
    df["amount_vs_history"] = (df["total_kes"] / df["prior_mean_total"]).fillna(1.0).clip(upper=50)
    age_hours = (df["placed_at"] - df["customer_created_at"]).dt.total_seconds().clip(lower=0) / 3600
    df["log_account_age_hours"] = np.log1p(age_hours)
    df["is_new_account"] = (age_hours < 48).astype(int)
    df["log_prior_orders"] = np.log1p(df["prior_orders"])

    ip_km = haversine_np(df["ip_geo_lat"].fillna(df["dest_lat"]), df["ip_geo_lng"].fillna(df["dest_lng"]),
                         df["dest_lat"], df["dest_lng"])
    df["ip_distance_km"] = ip_km
    df["log_ip_distance_km"] = np.log1p(ip_km)
    df["ip_far_from_destination"] = (ip_km > 150).astype(int)
    df["is_pickup"] = df["delivery_sub_county_id"].isna().astype(int)
    df["dest_outside_home_county"] = ((df["dest_county_id"].notna())
                                      & (df["dest_county_id"] != df["home_county_id"])).astype(int)

    df["log_total"] = np.log1p(df["total_kes"])
    df["discount_ratio"] = df["discount_kes"] / df["subtotal_kes"].clip(lower=1)
    df["log_unit_count"] = np.log1p(df["unit_count"])
    df["log_max_unit_price"] = np.log1p(df["max_unit_price"])
    df["log_weight"] = np.log1p(df["total_weight_kg"])

    local = to_local_naive(df["placed_at"])
    df["hour_sin"], df["hour_cos"] = cyclical(local.dt.hour, 24)
    df["is_night"] = ((local.dt.hour < 6) | (local.dt.hour >= 22)).astype(int)
    df["is_weekend"] = (local.dt.day_of_week >= 5).astype(int)
    return df


# ----------------------------------------------------------------------------- 2b. lead scoring classification
LEAD_SPEC = FeatureSpec(
    name="lead_scoring",
    numeric=["urgency_hits", "description_words", "log_budget", "budget_missing", "attachments_count",
             "has_attachments", "is_urban", "log_prior_orders", "log_prior_spend", "is_after_hours", "is_weekend"],
    categorical=["service_type", "channel", "customer_kind", "region"],
    target="priority", time_col="created_at", id_col="lead_id",
)
URGENCY_PATTERN = re.compile(
    r"\b(urgent|asap|emergency|burst|leak\w*|flood\w*|overflow\w*|today|blocked|haraka|sasa hivi)\b", re.IGNORECASE)


def build_lead_features() -> tuple[pd.DataFrame, FeatureSpec]:
    df = read_sql("""
        SELECT q.id::text AS lead_id, q.created_at, q.service_type, q.description,
               q.estimated_budget_kes::float8 AS estimated_budget_kes, q.channel::text AS channel,
               q.attachments_count, q.priority::text AS priority, sc.is_urban, c.region,
               coalesce(cu.kind::text, 'anonymous') AS customer_kind,
               coalesce(h.prior_orders, 0) AS prior_orders, coalesce(h.prior_spend, 0)::float8 AS prior_spend
        FROM quote_requests q
        JOIN sub_counties sc ON sc.id = q.sub_county_id
        JOIN counties c      ON c.id = sc.county_id
        LEFT JOIN customers cu ON cu.id = q.customer_id
        LEFT JOIN LATERAL (
            SELECT count(*)::int AS prior_orders, sum(o.total_kes) AS prior_spend
            FROM orders o
            WHERE o.customer_id = q.customer_id AND o.placed_at < q.created_at AND o.status <> 'cancelled') h ON true
        WHERE q.priority IS NOT NULL
        ORDER BY q.created_at
    """, parse_dates=["created_at"])
    if df.empty:
        return df, LEAD_SPEC
    return derive_lead(df), LEAD_SPEC


def derive_lead(df: pd.DataFrame) -> pd.DataFrame:
    """Pure row-level transforms shared by training and serving (mutates and returns df).

    Requires: description, estimated_budget_kes, attachments_count, is_urban, prior_orders, prior_spend,
    created_at (tz-aware).
    """
    df["urgency_hits"] = df["description"].str.count(URGENCY_PATTERN.pattern, flags=re.IGNORECASE)
    df["description_words"] = df["description"].str.split().str.len()
    df["budget_missing"] = df["estimated_budget_kes"].isna().astype(int)
    df["log_budget"] = np.log1p(df["estimated_budget_kes"].fillna(0))
    df["has_attachments"] = (df["attachments_count"] > 0).astype(int)
    df["is_urban"] = df["is_urban"].astype(int)
    df["log_prior_orders"] = np.log1p(df["prior_orders"])
    df["log_prior_spend"] = np.log1p(df["prior_spend"])
    local = to_local_naive(df["created_at"])
    df["is_after_hours"] = ((local.dt.hour < 8) | (local.dt.hour >= 18)).astype(int)
    df["is_weekend"] = (local.dt.day_of_week >= 5).astype(int)
    return df


# ----------------------------------------------------------------------------- 3. Fundi Bundler baskets
def build_baskets() -> tuple[pd.DataFrame, dict[str, str]]:
    """One-hot basket matrix (orders x SKUs, bool) and a SKU -> product UUID map."""
    lines = read_sql("""
        SELECT oi.order_id::text AS order_id, p.sku, p.id::text AS product_id
        FROM order_items oi
        JOIN orders o   ON o.id = oi.order_id
        JOIN products p ON p.id = oi.product_id
        LEFT JOIN fraud_labels fl ON fl.order_id = o.id
        WHERE o.status NOT IN ('cancelled', 'refunded') AND coalesce(fl.is_fraud, false) = false
    """)
    sku_map = dict(zip(lines["sku"], lines["product_id"]))
    if lines.empty:
        return pd.DataFrame(), sku_map
    basket = pd.crosstab(lines["order_id"], lines["sku"]).gt(0)
    basket = basket.loc[basket.sum(axis=1) >= 2]   # single-item orders carry no co-purchase signal
    basket.columns.name = None
    return basket, sku_map


# ----------------------------------------------------------------------------- 4. product segmentation
SEGMENT_SPEC = FeatureSpec(
    name="product_segments",
    numeric=["log_views", "view_to_purchase_ratio", "cart_rate", "log_units_per_line", "return_rate",
             "log_velocity_90d", "trend_90d", "seasonality_cv", "price_elasticity", "log_base_price"],
    id_col="product_id",
)


def _price_elasticity(weekly: pd.DataFrame) -> float:
    """Slope of log(units) on log(price multiplier) across weeks; 0 when not identifiable."""
    w = weekly[(weekly["units"] > 0) & (weekly["multiplier"] > 0)]
    if len(w) < 8 or w["multiplier"].std() < 0.005:
        return 0.0
    slope = np.polyfit(np.log(w["multiplier"]), np.log(w["units"]), 1)[0]
    return float(np.clip(slope, -6, 3))


def build_segment_features() -> tuple[pd.DataFrame, FeatureSpec]:
    products = read_sql("""
        SELECT p.id::text AS product_id, p.sku, p.name, p.base_price_kes::float8 AS base_price_kes,
               c.slug AS category
        FROM products p JOIN categories c ON c.id = p.category_id
        WHERE p.is_active
    """)
    sales = read_sql("""
        SELECT oi.order_id::text AS order_id, oi.product_id::text AS product_id, o.placed_at, oi.quantity,
               (oi.unit_price_kes / oi.base_price_kes)::float8 AS multiplier, oi.line_total_kes::float8 AS revenue
        FROM order_items oi
        JOIN orders o ON o.id = oi.order_id
        LEFT JOIN fraud_labels fl ON fl.order_id = o.id
        WHERE o.status NOT IN ('cancelled') AND coalesce(fl.is_fraud, false) = false
    """, parse_dates=["placed_at"])
    events = read_sql("""
        SELECT product_id::text AS product_id,
               count(*) FILTER (WHERE kind = 'product_view') AS views,
               count(*) FILTER (WHERE kind = 'add_to_cart')  AS carts
        FROM user_events WHERE product_id IS NOT NULL GROUP BY product_id
    """)
    returns = read_sql("""
        SELECT product_id::text AS product_id, sum(quantity)::int AS returned_units
        FROM returns GROUP BY product_id
    """)
    if products.empty:
        return products, SEGMENT_SPEC

    sales["day"] = to_local_naive(sales["placed_at"])
    as_of = sales["day"].max() if not sales.empty else pd.Timestamp.now()
    agg = sales.groupby("product_id").agg(orders=("order_id", "nunique"), units=("quantity", "sum"),
                                          lines=("quantity", "size"), revenue=("revenue", "sum"))
    recent = sales[sales["day"] > as_of - pd.Timedelta(days=90)].groupby("product_id")["quantity"].sum()
    previous = sales[(sales["day"] <= as_of - pd.Timedelta(days=90))
                     & (sales["day"] > as_of - pd.Timedelta(days=180))].groupby("product_id")["quantity"].sum()

    sales["ym"] = sales["day"].dt.to_period("M")
    monthly = sales.groupby(["product_id", "ym"])["quantity"].sum().reset_index()
    monthly["month"] = monthly["ym"].dt.month
    by_month = monthly.groupby(["product_id", "month"])["quantity"].mean().unstack(fill_value=0)
    seasonality = (by_month.std(axis=1) / by_month.mean(axis=1).replace(0, np.nan)).fillna(0)

    sales["week"] = sales["day"].dt.to_period("W")
    weekly = sales.groupby(["product_id", "week"]).agg(units=("quantity", "sum"), multiplier=("multiplier", "mean"))
    elasticity = weekly.groupby(level=0).apply(lambda g: _price_elasticity(g.reset_index(drop=True)))

    df = (products.set_index("product_id")
          .join(agg).join(events.set_index("product_id")).join(returns.set_index("product_id"))
          .join(recent.rename("units_90d")).join(previous.rename("units_prev_90d"))
          .join(seasonality.rename("seasonality_cv")).join(elasticity.rename("price_elasticity")))
    fill_zero = ["orders", "units", "lines", "revenue", "views", "carts", "returned_units", "units_90d",
                 "units_prev_90d", "seasonality_cv", "price_elasticity"]
    df[fill_zero] = df[fill_zero].fillna(0)

    df["log_views"] = np.log1p(df["views"])
    df["view_to_purchase_ratio"] = df["orders"] / df["views"].clip(lower=1)
    df["cart_rate"] = df["carts"] / df["views"].clip(lower=1)
    df["log_units_per_line"] = np.log1p(df["units"] / df["lines"].clip(lower=1))
    df["return_rate"] = df["returned_units"] / df["units"].clip(lower=1)
    df["log_velocity_90d"] = np.log1p(df["units_90d"] / 90)
    df["trend_90d"] = np.log((df["units_90d"] + 1) / (df["units_prev_90d"] + 1))
    df["log_base_price"] = np.log(df["base_price_kes"])
    return df.reset_index(), SEGMENT_SPEC


# ----------------------------------------------------------------------------- orchestration
def save_frame(df: pd.DataFrame, name: str) -> Path:
    settings.feature_dir.mkdir(parents=True, exist_ok=True)
    try:
        import pyarrow  # noqa: F401
        path = settings.feature_dir / f"{name}.parquet"
        df.to_parquet(path, index=False)
    except ImportError:
        path = settings.feature_dir / f"{name}.csv"
        df.to_csv(path, index=False)
    return path


def build_all(save: bool = True) -> dict[str, tuple[pd.DataFrame, FeatureSpec | None]]:
    datasets: dict[str, tuple[pd.DataFrame, FeatureSpec | None]] = {
        "delivery_cost": build_delivery_features(),
        "dynamic_pricing": build_pricing_features(),
        "fraud": build_fraud_features(),
        "lead_scoring": build_lead_features(),
        "product_segments": build_segment_features(),
    }
    baskets, _ = build_baskets()
    datasets["fundi_baskets"] = (baskets.reset_index() if not baskets.empty else baskets, None)
    if save:
        for name, (frame, _spec) in datasets.items():
            if not frame.empty:
                save_frame(frame, name)
    return datasets
