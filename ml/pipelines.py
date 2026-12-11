"""Scikit-Learn / MLxtend pipelines: preprocessing, training, evaluation, persistence and registry."""
from __future__ import annotations

import inspect
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from mlxtend.frequent_patterns import association_rules, fpgrowth
from sklearn.cluster import KMeans
from sklearn.compose import ColumnTransformer, TransformedTargetRegressor
from sklearn.ensemble import GradientBoostingRegressor, HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (accuracy_score, average_precision_score, classification_report, f1_score,
                             mean_absolute_error, mean_absolute_percentage_error, precision_recall_curve,
                             r2_score, roc_auc_score, root_mean_squared_error, silhouette_score)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from .config import settings
from .db import connect
from .features import FeatureSpec


@dataclass
class TrainResult:
    name: str
    model_id: int
    algorithm: str
    rows: int
    metrics: dict[str, Any]
    artifact_path: Path | None


# ----------------------------------------------------------------------------- shared building blocks
def make_preprocessor(spec: FeatureSpec) -> ColumnTransformer:
    numeric = Pipeline([("impute", SimpleImputer(strategy="median")), ("scale", StandardScaler())])
    categorical = Pipeline([
        ("impute", SimpleImputer(strategy="most_frequent")),
        ("onehot", OneHotEncoder(handle_unknown="infrequent_if_exist", min_frequency=5, sparse_output=False)),
    ])
    transformers: list[tuple[str, Any, list[str]]] = [("num", numeric, spec.numeric)]
    if spec.categorical:
        transformers.append(("cat", categorical, spec.categorical))
    return ColumnTransformer(transformers, verbose_feature_names_out=True)


def time_split(df: pd.DataFrame, time_col: str, test_fraction: float = 0.2) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Out-of-time split: train on the past, evaluate on the most recent slice."""
    ordered = df.sort_values(time_col)
    cut = int(len(ordered) * (1 - test_fraction))
    return ordered.iloc[:cut], ordered.iloc[cut:]


def _version() -> str:
    return datetime.now(timezone.utc).strftime("v%Y%m%dT%H%M%S")


def _jsonable(value: Any) -> Any:
    if isinstance(value, (np.floating, float)):
        return None if not math.isfinite(float(value)) else float(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _hyperparameters(estimator: Any) -> dict[str, Any]:
    return {k: v for k, v in estimator.get_params(deep=False).items()
            if isinstance(v, (int, float, str, bool, type(None)))}


def _feature_names(pipeline: Pipeline) -> list[str]:
    return [str(n) for n in pipeline.named_steps["prep"].get_feature_names_out()]


def _top_importances(names: list[str], values: np.ndarray, k: int = 12) -> dict[str, float]:
    order = np.argsort(-np.abs(values))[:k]
    return {names[i]: round(float(values[i]), 5) for i in order}


def save_artifact(name: str, version: str, payload: dict[str, Any]) -> Path:
    directory = settings.artifact_dir / name
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{version}.joblib"
    joblib.dump(payload, path)
    (directory / "LATEST").write_text(version, encoding="utf-8")
    return path


def register_model(conn, *, name: str, task: str, version: str, algorithm: str, artifact_path: Path | None,
                   feature_names: list[str], hyperparameters: dict[str, Any], metrics: dict[str, Any],
                   training_rows: int) -> int:
    """Insert into ml_models and make it the single active version for `name`."""
    conn.execute("UPDATE ml_models SET is_active = false WHERE name = %s AND is_active", (name,))
    return conn.execute(
        """INSERT INTO ml_models (name, task, version, algorithm, artifact_path, feature_names, hyperparameters,
                                  metrics, training_rows, is_active)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, true) RETURNING id""",
        (name, task, version, algorithm, str(artifact_path) if artifact_path else None,
         json.dumps(feature_names), json.dumps(_jsonable(hyperparameters)), json.dumps(_jsonable(metrics)),
         training_rows)).fetchone()[0]


def _finish(name: str, task: str, algorithm: str, pipeline: Any, spec: FeatureSpec | None, rows: int,
            metrics: dict[str, Any], extra: dict[str, Any] | None = None) -> TrainResult:
    version = _version()
    payload = {"name": name, "version": version, "pipeline": pipeline, "spec": spec, "metrics": metrics,
               **(extra or {})}
    path = save_artifact(name, version, payload)
    with connect() as conn:
        model_id = register_model(conn, name=name, task=task, version=version, algorithm=algorithm,
                                  artifact_path=path, feature_names=spec.inputs if spec else [],
                                  hyperparameters=_hyperparameters(pipeline.named_steps["model"])
                                  if isinstance(pipeline, Pipeline) else {},
                                  metrics=metrics, training_rows=rows)
    return TrainResult(name, model_id, algorithm, rows, metrics, path)


# ----------------------------------------------------------------------------- 1. regression
def build_delivery_pipeline(spec: FeatureSpec, seed: int) -> Pipeline:
    gbr = GradientBoostingRegressor(loss="huber", n_estimators=400, learning_rate=0.05, max_depth=3,
                                    subsample=0.8, min_samples_leaf=10, random_state=seed)
    # Delivery costs are right-skewed; fit in log space, predict in KES.
    model = TransformedTargetRegressor(regressor=gbr, func=np.log1p, inverse_func=np.expm1)
    return Pipeline([("prep", make_preprocessor(spec)), ("model", model)])


def train_delivery_cost(df: pd.DataFrame, spec: FeatureSpec) -> TrainResult:
    if len(df) < 100:
        raise ValueError(f"delivery_cost needs >= 100 completed deliveries, found {len(df)}")
    train, test = time_split(df, spec.time_col)
    pipe = build_delivery_pipeline(spec, settings.random_seed)
    pipe.fit(train[spec.inputs], train[spec.target])
    pred = pipe.predict(test[spec.inputs])
    baseline = test["vehicle_class"].map(train.groupby("vehicle_class")[spec.target].median()) \
        .fillna(train[spec.target].median())
    names = _feature_names(pipe)
    metrics = {
        "mae_kes": mean_absolute_error(test[spec.target], pred),
        "rmse_kes": root_mean_squared_error(test[spec.target], pred),
        "mape": mean_absolute_percentage_error(test[spec.target], pred),
        "r2": r2_score(test[spec.target], pred),
        "baseline_mae_kes_vehicle_median": mean_absolute_error(test[spec.target], baseline),
        "train_rows": len(train), "test_rows": len(test),
        "top_features": _top_importances(names, pipe.named_steps["model"].regressor_.feature_importances_),
    }
    pipe.fit(df[spec.inputs], df[spec.target])   # refit on all data for serving
    return _finish("delivery_cost", "regression", "GradientBoostingRegressor(huber, log-target)", pipe, spec,
                   len(df), metrics)


def build_pricing_pipeline(spec: FeatureSpec, seed: int) -> Pipeline:
    # HistGradientBoosting: accuracy on par with a 250-tree RandomForest (R2 0.840 vs 0.846 on the
    # out-of-time split) at ~1/5 of the single-row latency, which matters for live cart pricing.
    gbr = HistGradientBoostingRegressor(max_iter=400, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=20,
                                        l2_regularization=1.0, random_state=seed)
    return Pipeline([("prep", make_preprocessor(spec)), ("model", gbr)])


def permutation_top_features(pipe: Pipeline, X: pd.DataFrame, y: pd.Series, seed: int, k: int = 12) -> dict[str, float]:
    """Model-agnostic importances on raw input columns (sampled for speed)."""
    sample = X.sample(min(len(X), 3000), random_state=seed)
    result = permutation_importance(pipe, sample, y.loc[sample.index], n_repeats=3, random_state=seed, n_jobs=1)
    return _top_importances(list(X.columns), result.importances_mean, k)


def train_dynamic_pricing(df: pd.DataFrame, spec: FeatureSpec) -> TrainResult:
    if len(df) < 200:
        raise ValueError(f"dynamic_pricing needs >= 200 order lines, found {len(df)}")
    train, test = time_split(df, spec.time_col)
    pipe = build_pricing_pipeline(spec, settings.random_seed)
    pipe.fit(train[spec.inputs], train[spec.target])
    pred = pipe.predict(test[spec.inputs])
    names = _feature_names(pipe)
    metrics = {
        "mae_multiplier": mean_absolute_error(test[spec.target], pred),
        "rmse_multiplier": root_mean_squared_error(test[spec.target], pred),
        "r2": r2_score(test[spec.target], pred),
        "mae_kes_per_unit": mean_absolute_error(test[spec.target] * test["base_price_kes"],
                                                pred * test["base_price_kes"]),
        "baseline_mae_multiplier_flat_price": mean_absolute_error(test[spec.target], np.ones(len(test))),
        "train_rows": len(train), "test_rows": len(test),
        "top_features": permutation_top_features(pipe, test[spec.inputs], test[spec.target], settings.random_seed),
    }
    pipe.fit(df[spec.inputs], df[spec.target])
    return _finish("dynamic_pricing", "regression", "HistGradientBoostingRegressor", pipe, spec, len(df), metrics,
                   {"guardrails": {"min_multiplier": 0.85, "max_multiplier": 1.30, "floor": "products.min_price_kes"}})


# ----------------------------------------------------------------------------- 2. classification
def build_fraud_pipeline(spec: FeatureSpec, seed: int) -> Pipeline:
    clf = LogisticRegression(C=0.5, class_weight="balanced", max_iter=5000, random_state=seed)
    return Pipeline([("prep", make_preprocessor(spec)), ("model", clf)])


def _split_with_both_classes(df: pd.DataFrame, spec: FeatureSpec) -> tuple[pd.DataFrame, pd.DataFrame, str]:
    train, test = time_split(df, spec.time_col, 0.25)
    if train[spec.target].nunique() == df[spec.target].nunique() and test[spec.target].nunique() > 1:
        return train, test, "out_of_time"
    train, test = train_test_split(df, test_size=0.25, stratify=df[spec.target], random_state=settings.random_seed)
    return train, test, "stratified_random"


def train_fraud(df: pd.DataFrame, spec: FeatureSpec) -> TrainResult:
    positives = int(df[spec.target].sum())
    if positives < 10 or len(df) - positives < 10:
        raise ValueError(f"fraud needs >= 10 examples per class, found {positives} fraud / {len(df) - positives} legit")
    train, test, split = _split_with_both_classes(df, spec)
    pipe = build_fraud_pipeline(spec, settings.random_seed)
    pipe.fit(train[spec.inputs], train[spec.target])
    proba = pipe.predict_proba(test[spec.inputs])[:, 1]
    precision, recall, thresholds = precision_recall_curve(test[spec.target], proba)
    f1 = 2 * precision[:-1] * recall[:-1] / np.clip(precision[:-1] + recall[:-1], 1e-12, None)
    best = int(np.argmax(f1))
    threshold = float(thresholds[best])
    flagged = proba >= threshold
    names = _feature_names(pipe)
    metrics = {
        "split": split,
        "roc_auc": roc_auc_score(test[spec.target], proba),
        "pr_auc": average_precision_score(test[spec.target], proba),
        "prevalence": float(test[spec.target].mean()),
        "review_threshold": threshold,
        "precision_at_threshold": float(precision[best]),
        "recall_at_threshold": float(recall[best]),
        "f1_at_threshold": float(f1[best]),
        "flag_rate_at_threshold": float(flagged.mean()),
        "train_rows": len(train), "test_rows": len(test), "train_positives": int(train[spec.target].sum()),
        "top_coefficients": _top_importances(names, pipe.named_steps["model"].coef_[0]),
    }
    pipe.fit(df[spec.inputs], df[spec.target])
    return _finish("fraud", "classification", "LogisticRegression(class_weight=balanced)", pipe, spec, len(df),
                   metrics, {"review_threshold": threshold, "block_threshold": max(0.98, threshold)})


def build_lead_pipeline(spec: FeatureSpec, seed: int) -> Pipeline:
    clf = LogisticRegression(C=1.0, class_weight="balanced", max_iter=5000, random_state=seed)
    return Pipeline([("prep", make_preprocessor(spec)), ("model", clf)])


def train_lead_scoring(df: pd.DataFrame, spec: FeatureSpec) -> TrainResult:
    if len(df) < 100 or df[spec.target].nunique() < 2:
        raise ValueError(f"lead_scoring needs >= 100 labelled leads with >= 2 classes, found {len(df)}")
    train, test, split = _split_with_both_classes(df, spec)
    pipe = build_lead_pipeline(spec, settings.random_seed)
    pipe.fit(train[spec.inputs], train[spec.target])
    pred = pipe.predict(test[spec.inputs])
    majority = train[spec.target].mode().iloc[0]
    metrics = {
        "split": split,
        "accuracy": accuracy_score(test[spec.target], pred),
        "macro_f1": f1_score(test[spec.target], pred, average="macro"),
        "baseline_accuracy_majority": accuracy_score(test[spec.target], np.full(len(test), majority)),
        "per_class": classification_report(test[spec.target], pred, output_dict=True, zero_division=0),
        "classes": [str(c) for c in pipe.named_steps["model"].classes_],
        "train_rows": len(train), "test_rows": len(test),
    }
    pipe.fit(df[spec.inputs], df[spec.target])
    return _finish("lead_scoring", "classification", "LogisticRegression(multinomial, balanced)", pipe, spec,
                   len(df), metrics)


# ----------------------------------------------------------------------------- 3. association rules
def mine_bundles(baskets: pd.DataFrame, sku_map: dict[str, str]) -> TrainResult:
    if baskets.empty or len(baskets) < 50:
        raise ValueError(f"fundi_bundler needs >= 50 multi-item baskets, found {len(baskets)}")
    min_support = settings.bundler_min_support
    itemsets = fpgrowth(baskets, min_support=min_support, use_colnames=True, max_len=3)
    while len(itemsets) < 20 and min_support > 0.002:     # sparse catalogues: relax support adaptively
        min_support /= 2
        itemsets = fpgrowth(baskets, min_support=min_support, use_colnames=True, max_len=3)

    kwargs: dict[str, Any] = {"metric": "lift", "min_threshold": settings.bundler_min_lift}
    if "num_itemsets" in inspect.signature(association_rules).parameters:
        kwargs["num_itemsets"] = len(baskets)
    rules = association_rules(itemsets, **kwargs)
    rules = rules[rules["confidence"] >= settings.bundler_min_confidence]
    rules = rules.sort_values(["lift", "confidence"], ascending=False).reset_index(drop=True)

    metrics = {
        "baskets": len(baskets), "items": baskets.shape[1], "min_support_used": min_support,
        "frequent_itemsets": len(itemsets), "rules": len(rules),
        "median_lift": float(rules["lift"].median()) if len(rules) else None,
        "top_rules": [
            {"if": sorted(r.antecedents), "then": sorted(r.consequents), "support": round(r.support, 4),
             "confidence": round(r.confidence, 3), "lift": round(r.lift, 2)}
            for r in rules.head(10).itertuples()
        ],
    }
    version = _version()
    path = save_artifact("fundi_bundler", version, {"name": "fundi_bundler", "version": version,
                                                     "rules": rules, "itemsets": itemsets, "metrics": metrics})

    def ids(items: frozenset) -> list[uuid.UUID]:
        return [uuid.UUID(sku_map[s]) for s in sorted(items)]

    def finite(value: float) -> float | None:
        return float(value) if math.isfinite(value) else None

    with connect() as conn:
        model_id = register_model(conn, name="fundi_bundler", task="association", version=version,
                                  algorithm="FP-Growth (mlxtend)", artifact_path=path,
                                  feature_names=sorted(baskets.columns.tolist()),
                                  hyperparameters={"min_support": min_support, "max_len": 3,
                                                   "min_confidence": settings.bundler_min_confidence,
                                                   "min_lift": settings.bundler_min_lift},
                                  metrics=metrics, training_rows=len(baskets))
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO association_rules (model_id, antecedents, consequents, support, confidence, lift,
                                                  leverage, conviction)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                [(model_id, ids(r.antecedents), ids(r.consequents), float(r.support), float(r.confidence),
                  float(r.lift), finite(r.leverage), finite(r.conviction)) for r in rules.itertuples()])
    return TrainResult("fundi_bundler", model_id, "FP-Growth", len(baskets), metrics, path)


# ----------------------------------------------------------------------------- 4. clustering
SEGMENT_LABELS = ("Bulk Contractor Deals", "Essential Repair Items", "Top Trending", "Big-Ticket Upgrades",
                  "Seasonal Picks", "Steady Sellers")
TRENDING_SHARE = 0.2   # top fifth of products by growth + velocity get the "Top Trending" badge


def label_segments(profile: pd.DataFrame) -> dict[int, str]:
    """Map K-Means clusters to storefront shelves by each cluster's defining trait (standardised centroids)."""
    z = (profile - profile.mean()) / profile.std(ddof=0).replace(0, 1)
    remaining = list(profile.index)
    labels: dict[int, str] = {}

    def take(score: pd.Series, label: str) -> None:
        best = int(score.loc[remaining].idxmax())
        labels[best] = label
        remaining.remove(best)

    take(z["log_units_per_line"], "Bulk Contractor Deals")                       # bought by the dozen
    take(z["view_to_purchase_ratio"] + z["cart_rate"] - z["log_base_price"],     # cheap, bought on sight
         "Essential Repair Items")
    for cluster in list(remaining):
        if z.loc[cluster, "trend_90d"] > 0.5 and z.loc[cluster, "log_velocity_90d"] > 0:
            labels[cluster] = "Top Trending"
        elif z.loc[cluster, "log_base_price"] > 0.5:
            labels[cluster] = "Big-Ticket Upgrades"
        elif z.loc[cluster, "seasonality_cv"] > 0.5:
            labels[cluster] = "Seasonal Picks"
        else:
            labels[cluster] = "Steady Sellers"
    return labels


def trending_scores(X: pd.DataFrame) -> pd.Series:
    """Per-product momentum score (z-scored 90-day growth + sales velocity) for the Top Trending rail."""
    def z(col: str) -> pd.Series:
        s = X[col]
        return (s - s.mean()) / (s.std(ddof=0) or 1.0)
    return z("trend_90d") + z("log_velocity_90d")


def cluster_products(df: pd.DataFrame, spec: FeatureSpec) -> TrainResult:
    n = len(df)
    if n < 8:
        raise ValueError(f"product_segments needs >= 8 products, found {n}")
    X = df[spec.numeric].fillna(0.0)
    scores: dict[int, float] = {}
    for k in range(3, min(8, n - 1)):
        pipe = Pipeline([("scale", StandardScaler()),
                         ("model", KMeans(n_clusters=k, n_init=20, random_state=settings.random_seed))])
        labels = pipe.fit_predict(X)
        scores[k] = float(silhouette_score(pipe.named_steps["scale"].transform(X), labels))
    best_k = max(scores, key=scores.get)
    pipe = Pipeline([("scale", StandardScaler()),
                     ("model", KMeans(n_clusters=best_k, n_init=20, random_state=settings.random_seed))])
    cluster_ids = pipe.fit_predict(X)
    distances = pipe.transform(X)[np.arange(n), cluster_ids]

    profile = X.assign(cluster=cluster_ids).groupby("cluster").mean()
    mapping = label_segments(profile)
    trend = trending_scores(X)
    is_trending = trend >= trend.quantile(1 - TRENDING_SHARE)
    df = df.assign(cluster_id=cluster_ids, segment_label=[mapping[c] for c in cluster_ids],
                   centroid_distance=distances, trend_score=trend.to_numpy(), is_trending=is_trending.to_numpy())

    metrics = {
        "trending_now": df.loc[df["is_trending"]].sort_values("trend_score", ascending=False)["sku"].tolist(),
        "k": best_k, "silhouette_by_k": scores, "silhouette": scores[best_k],
        "inertia": float(pipe.named_steps["model"].inertia_),
        "segments": {mapping[c]: sorted(df.loc[df["cluster_id"] == c, "sku"].tolist()) for c in sorted(mapping)},
        "cluster_profiles": {f"{c}:{mapping[c]}": {k: round(float(v), 4) for k, v in row.items()}
                             for c, row in profile.iterrows()},
    }
    version = _version()
    path = save_artifact("product_segments", version, {"name": "product_segments", "version": version,
                                                        "pipeline": pipe, "spec": spec, "labels": mapping,
                                                        "metrics": metrics})
    with connect() as conn:
        model_id = register_model(conn, name="product_segments", task="clustering", version=version,
                                  algorithm="StandardScaler + KMeans", artifact_path=path,
                                  feature_names=spec.numeric, hyperparameters={"n_clusters": best_k, "n_init": 20},
                                  metrics=metrics, training_rows=n)
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO product_segments (product_id, model_id, cluster_id, segment_label, centroid_distance,
                                                 features)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                [(uuid.UUID(r.product_id), model_id, int(r.cluster_id), r.segment_label, float(r.centroid_distance),
                  json.dumps({**{f: round(float(getattr(r, f)), 5) for f in spec.numeric},
                              "trend_score": round(float(r.trend_score), 4), "is_trending": bool(r.is_trending)}))
                 for r in df.itertuples()])
    return TrainResult("product_segments", model_id, "KMeans", n, metrics, path)


# ----------------------------------------------------------------------------- inference helper (used by Phase 2)
def load_active_artifact(name: str) -> dict[str, Any]:
    directory = settings.artifact_dir / name
    version = (directory / "LATEST").read_text(encoding="utf-8").strip()
    return joblib.load(directory / f"{version}.joblib")
