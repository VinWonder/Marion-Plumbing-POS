"""Loads the active model of each kind (ml_models.is_active) and runs inference off the event loop."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import joblib
import numpy as np
import pandas as pd
from psycopg import AsyncConnection

from ml.config import settings as ml_settings

log = logging.getLogger("marion.models")
SERVED_MODELS = ("delivery_cost", "dynamic_pricing", "fraud", "lead_scoring", "product_segments")


@dataclass(frozen=True)
class LoadedModel:
    name: str
    model_id: int
    version: str
    payload: dict[str, Any]

    @property
    def pipeline(self) -> Any:
        return self.payload["pipeline"]

    @property
    def inputs(self) -> list[str]:
        return self.payload["spec"].inputs


def _resolve_path(name: str, version: str, stored: str | None) -> Path:
    if stored and Path(stored).exists():
        return Path(stored)
    return ml_settings.artifact_dir / name / f"{version}.joblib"


def _load(name: str, version: str, stored: str | None) -> dict[str, Any]:
    payload = joblib.load(_resolve_path(name, version, stored))
    model = payload.get("pipeline")
    # Single-row serving: thread fan-out costs more than it saves.
    if model is not None and hasattr(model, "named_steps"):
        estimator = model.named_steps.get("model")
        if estimator is not None and hasattr(estimator, "n_jobs"):
            estimator.n_jobs = 1
    return payload


class ModelRegistry:
    def __init__(self) -> None:
        self._models: dict[str, LoadedModel] = {}
        self.errors: dict[str, str] = {}

    async def load(self, conn: AsyncConnection) -> dict[str, str]:
        cur = await conn.execute(
            "SELECT id, name, version, artifact_path FROM ml_models WHERE is_active AND name = ANY(%s)",
            (list(SERVED_MODELS),))
        rows = await cur.fetchall()
        models: dict[str, LoadedModel] = {}
        errors: dict[str, str] = {}
        for row in rows:
            try:
                payload = await asyncio.to_thread(_load, row["name"], row["version"], row["artifact_path"])
                models[row["name"]] = LoadedModel(row["name"], row["id"], row["version"], payload)
            except Exception as exc:  # a broken artifact must not take the API down; endpoints fall back
                errors[row["name"]] = repr(exc)
                log.exception("failed to load model %s %s", row["name"], row["version"])
        for name in SERVED_MODELS:
            if name not in models and name not in errors:
                errors[name] = "no active model registered"
        self._models, self.errors = models, errors
        return {name: m.version for name, m in models.items()}

    def get(self, name: str) -> LoadedModel | None:
        return self._models.get(name)

    def versions(self) -> dict[str, dict[str, Any]]:
        return {name: {"model_id": m.model_id, "version": m.version} for name, m in self._models.items()}

    async def predict(self, name: str, frame: pd.DataFrame) -> np.ndarray | None:
        model = self.get(name)
        if model is None:
            return None
        return await asyncio.to_thread(model.pipeline.predict, frame[model.inputs])

    async def predict_proba(self, name: str, frame: pd.DataFrame) -> tuple[np.ndarray, list[str]] | None:
        model = self.get(name)
        if model is None:
            return None
        proba = await asyncio.to_thread(model.pipeline.predict_proba, frame[model.inputs])
        return proba, [str(c) for c in model.pipeline.named_steps["model"].classes_]
