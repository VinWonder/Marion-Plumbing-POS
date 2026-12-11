"""Runtime configuration, read from environment variables (or a .env file at the project root)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


def _path(env_name: str, default: str) -> Path:
    value = Path(os.getenv(env_name, default))
    return value if value.is_absolute() else PROJECT_ROOT / value


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv(
        "DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/marion"))
    db_schema: str = field(default_factory=lambda: os.getenv("DB_SCHEMA", "marion"))
    artifact_dir: Path = field(default_factory=lambda: _path("ARTIFACT_DIR", "artifacts/models"))
    feature_dir: Path = field(default_factory=lambda: _path("FEATURE_DIR", "artifacts/features"))
    schema_file: Path = PROJECT_ROOT / "database" / "schema.sql"
    random_seed: int = field(default_factory=lambda: int(os.getenv("RANDOM_SEED", "42")))
    # Orders younger than this are excluded from fraud training unless explicitly labelled,
    # because chargebacks / reversals have not had time to arrive.
    fraud_label_maturity_days: int = field(default_factory=lambda: int(os.getenv("FRAUD_LABEL_MATURITY_DAYS", "30")))
    # Fundi Bundler mining thresholds
    bundler_min_support: float = field(default_factory=lambda: float(os.getenv("BUNDLER_MIN_SUPPORT", "0.01")))
    bundler_min_confidence: float = field(default_factory=lambda: float(os.getenv("BUNDLER_MIN_CONFIDENCE", "0.25")))
    bundler_min_lift: float = field(default_factory=lambda: float(os.getenv("BUNDLER_MIN_LIFT", "1.5")))


settings = Settings()
