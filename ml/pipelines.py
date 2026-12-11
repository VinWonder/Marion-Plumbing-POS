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
