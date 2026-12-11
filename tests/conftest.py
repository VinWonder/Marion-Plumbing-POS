"""Integration-test harness.

Runs the real app (lifespan, pool, models, LISTEN task) against a seeded + trained database:

    python -m ml all                     # against the test database
    $env:MARION_TEST_DATABASE_URL = "postgresql://postgres@localhost:5433/marion"
    python -m pytest -q

The tests create orders, payments and leads, so never point them at production.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

TEST_DB = os.environ.get("MARION_TEST_DATABASE_URL")
if not TEST_DB:
    pytest.exit("Set MARION_TEST_DATABASE_URL to a seeded, trained, NON-production database", returncode=2)

os.environ.update({
    "DATABASE_URL": TEST_DB, "APP_ENV": "test", "MPESA_ENV": "mock", "ADMIN_API_KEY": "test-admin-key",
    "SIGNING_SECRET": "test-signing-secret-0123456789abcdef", "TRUST_PROXY": "true",
    "MPESA_CALLBACK_TOKEN": "test-callback-token",
})

import psycopg  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402

from api.main import app  # noqa: E402

ADMIN = {"X-Admin-Key": "test-admin-key"}
BACKEND_OPTIONS = {"loop_factory": asyncio.SelectorEventLoop} if sys.platform == "win32" else {}


@pytest.fixture(scope="session")
def client():
    with TestClient(app, backend_options=BACKEND_OPTIONS) as c:
        yield c


@pytest.fixture()
def db():
    with psycopg.connect(TEST_DB, autocommit=True, row_factory=dict_row,
                         options="-c search_path=marion,public") as conn:
        yield conn


@pytest.fixture(scope="session")
def sku():
    with psycopg.connect(TEST_DB, row_factory=dict_row, options="-c search_path=marion,public") as conn:
        rows = conn.execute("SELECT sku, id::text AS id FROM products").fetchall()
    return {r["sku"]: r["id"] for r in rows}


@pytest.fixture(scope="session")
def loyal_customer():
    """A seeded customer with a long, clean order history (low fraud risk)."""
    with psycopg.connect(TEST_DB, row_factory=dict_row, options="-c search_path=marion,public") as conn:
        return conn.execute("""
            SELECT c.phone_e164, c.full_name, c.default_sub_county_id
            FROM customers c JOIN orders o ON o.customer_id = c.id
            LEFT JOIN fraud_labels fl ON fl.order_id = o.id
            WHERE c.kind = 'fundi'
            GROUP BY c.id HAVING count(*) >= 8 AND bool_and(coalesce(fl.is_fraud, false) = false)
            ORDER BY count(*) DESC LIMIT 1""").fetchone()


def stock(db, branch_id: int, product_id: str) -> dict:
    return db.execute("""SELECT quantity_on_hand, quantity_reserved FROM inventory
                         WHERE branch_id = %s AND product_id = %s""", (branch_id, product_id)).fetchone()
