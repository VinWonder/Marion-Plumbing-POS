"""Database access: SQLAlchemy engine for pandas reads, psycopg connections for bulk writes."""
from __future__ import annotations

import atexit
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, Iterator, Sequence

import pandas as pd
import psycopg
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .config import settings


def _libpq_url(url: str) -> str:
    return url.replace("postgresql+psycopg://", "postgresql://", 1)


def _sqlalchemy_url(url: str) -> str:
    if url.startswith("postgresql+psycopg://"):
        return url
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url.replace("postgresql://", "postgresql+psycopg://", 1)


_SEARCH_PATH_OPTION = f"-c search_path={settings.db_schema},public"
_engine: Engine | None = None


def engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(
            _sqlalchemy_url(settings.database_url),
            connect_args={"options": _SEARCH_PATH_OPTION},
            pool_pre_ping=True,
        )
        atexit.register(_engine.dispose)
    return _engine


@contextmanager
def connect(autocommit: bool = False) -> Iterator[psycopg.Connection]:
    conn = psycopg.connect(_libpq_url(settings.database_url), options=_SEARCH_PATH_OPTION, autocommit=autocommit)
    try:
        yield conn
        if not autocommit:
            conn.commit()
    except Exception:
        if not autocommit:
            conn.rollback()
        raise
    finally:
        conn.close()


def read_sql(query: str, params: dict[str, Any] | None = None, parse_dates: Sequence[str] | None = None) -> pd.DataFrame:
    with engine().connect() as conn:
        return pd.read_sql(text(query), conn, params=params, parse_dates=list(parse_dates or []))


def apply_schema() -> None:
    """Execute database/schema.sql (drops and recreates the `marion` schema)."""
    # utf-8-sig drops a byte-order mark that Windows editors / PowerShell may add; Postgres rejects it.
    sql = settings.schema_file.read_text(encoding="utf-8-sig")
    with connect(autocommit=True) as conn:
        conn.execute(sql)


def copy_rows(conn: psycopg.Connection, table: str, columns: Sequence[str], rows: Iterable[Sequence[Any]]) -> int:
    """Bulk insert with COPY. Values must already be Python-native (str/int/float/Decimal/datetime/UUID/None)."""
    count = 0
    cols = ", ".join(columns)
    with conn.cursor() as cur:
        with cur.copy(f"COPY {table} ({cols}) FROM STDIN") as copy:
            for row in rows:
                copy.write_row(row)
                count += 1
    return count


@contextmanager
def pipeline_run(stage: str) -> Iterator[dict[str, Any]]:
    """Log a pipeline stage into ml_pipeline_runs. Mutate the yielded dict to attach details/rows."""
    with connect(autocommit=True) as conn:
        run_id = conn.execute(
            "INSERT INTO ml_pipeline_runs (stage, status) VALUES (%s, 'running') RETURNING id", (stage,)
        ).fetchone()[0]
    info: dict[str, Any] = {"rows_processed": None, "details": {}}
    try:
        yield info
    except Exception as exc:
        with connect(autocommit=True) as conn:
            conn.execute(
                "UPDATE ml_pipeline_runs SET status='failed', finished_at=%s, details=%s WHERE id=%s",
                (datetime.now(timezone.utc), json.dumps({"error": repr(exc), **info["details"]}, default=str), run_id),
            )
        raise
    with connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE ml_pipeline_runs SET status='success', finished_at=%s, rows_processed=%s, details=%s WHERE id=%s",
            (datetime.now(timezone.utc), info["rows_processed"], json.dumps(info["details"], default=str), run_id),
        )
