"""Training/serving parity for fraud features, and the live SSE inventory stream over a real socket."""
from __future__ import annotations

import asyncio
import sys
import threading
import time

import httpx
import numpy as np
import pandas as pd
import psycopg
import uvicorn
from psycopg import AsyncConnection

from api.db import CONNECT_KWARGS, conninfo
from api.main import app
from api.services.fraud import order_features
from ml.features import build_fraud_features

from .conftest import TEST_DB

LOOP = {"loop_factory": asyncio.SelectorEventLoop} if sys.platform == "win32" else {}


def test_online_fraud_features_match_training_features():
    offline, spec = build_fraud_features()
    historical = offline[offline["placed_at"] < pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=3)]
    sample = historical.sample(60, random_state=7).set_index("order_id")

    async def online() -> pd.DataFrame:
        async with await AsyncConnection.connect(conninfo(), **CONNECT_KWARGS) as conn:
            frames = [await order_features(conn, oid, "post_payment") for oid in sample.index]
        return pd.concat(frames).set_index("order_id")

    served = asyncio.run(online(), **LOOP).loc[sample.index]
    for col in spec.numeric:
        np.testing.assert_allclose(served[col].astype(float), sample[col].astype(float), rtol=1e-6, atol=1e-6,
                                   err_msg=f"training/serving skew in {col}")
    for col in spec.categorical:
        assert (served[col].astype(str) == sample[col].astype(str)).all(), f"training/serving skew in {col}"


def test_inventory_changes_stream_over_sse():
    saved = {k: getattr(app.state, k) for k in ("pool", "registry", "broadcaster", "mpesa")}
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8765, log_level="warning"))
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(), **LOOP), daemon=True)
    thread.start()
    try:
        deadline = time.time() + 20
        while not (server.started and app.state.broadcaster.connected.is_set()):
            assert time.time() < deadline, "server did not start"
            time.sleep(0.1)
        with psycopg.connect(TEST_DB, autocommit=True, options="-c search_path=marion,public") as conn:
            product_id, branch_id = conn.execute(
                "SELECT product_id::text, branch_id FROM inventory WHERE branch_id = 1 LIMIT 1").fetchone()

            def bump() -> None:
                time.sleep(1.0)
                conn.execute("""INSERT INTO inventory_movements (branch_id, product_id, delta_on_hand, reason, reference)
                                VALUES (%s, %s, 1, 'adjustment', 'sse-test')""", (branch_id, product_id))

            threading.Thread(target=bump, daemon=True).start()
            event = None
            with httpx.stream("GET", "http://127.0.0.1:8765/api/inventory/stream",
                              params={"product_ids": product_id}, timeout=15) as resp:
                assert resp.headers["content-type"].startswith("text/event-stream")
                lines = resp.iter_lines()
                for line in lines:
                    if line.startswith("event: stock"):
                        event = next(lines)
                        break
        assert event is not None and event.startswith("data: ")
        assert product_id in event and "Nyamakima" in event and '"reason": "adjustment"' in event
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        for k, v in saved.items():
            setattr(app.state, k, v)
