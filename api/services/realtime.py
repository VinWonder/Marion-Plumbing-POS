"""Live inventory fan-out (Postgres LISTEN/NOTIFY -> Server-Sent Events) and periodic housekeeping jobs."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from ..db import CONNECT_KWARGS, conninfo
from .checkout import expire_reservations
from .common import stock_message

log = logging.getLogger("marion.realtime")


class InventoryBroadcaster:
    """One LISTEN connection per process; each SSE client gets a bounded queue (slow clients drop events)."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._branches: dict[int, str] = {}
        self._task: asyncio.Task | None = None
        self.connected = asyncio.Event()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="inventory-listener")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _load_branches(self, conn: AsyncConnection | None = None) -> None:
        if conn is None:
            async with await AsyncConnection.connect(conninfo(), **CONNECT_KWARGS) as own:
                return await self._load_branches(own)
        cur = await conn.execute("SELECT id, name FROM branches")
        self._branches = {r["id"]: r["name"] for r in await cur.fetchall()}

    def _publish(self, event: dict[str, Any]) -> None:
        branch = self._branches.get(event["branch_id"], f"branch {event['branch_id']}")
        event["branch_name"] = branch
        event["message"] = stock_message(event["available"], event.get("reorder_level") or 5, branch)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass

    async def _run(self) -> None:
        backoff = 1.0
        while True:
            try:
                async with await AsyncConnection.connect(conninfo(), **CONNECT_KWARGS) as conn:
                    await self._load_branches(conn)
                    await conn.execute("LISTEN inventory_changed")
                    self.connected.set()
                    backoff = 1.0
                    async for notify in conn.notifies():
                        try:
                            event = json.loads(notify.payload)
                            if event["branch_id"] not in self._branches:   # a branch opened since startup
                                await self._load_branches()
                            self._publish(event)
                        except (ValueError, KeyError):
                            log.warning("bad inventory notification: %s", notify.payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                self.connected.clear()
                log.exception("inventory listener lost connection; retrying in %.0fs", backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)


async def housekeeping(pool: AsyncConnectionPool, interval_seconds: float = 60.0) -> None:
    """Release expired reservations every minute; snapshot stock once per day for the pricing model."""
    last_snapshot = None
    while True:
        try:
            expired = await expire_reservations(pool)
            if expired:
                log.info("expired %d unpaid orders", expired)
            async with pool.connection() as conn:
                cur = await conn.execute("SELECT (now() AT TIME ZONE 'Africa/Nairobi')::date AS d")
                today = (await cur.fetchone())["d"]
                if today != last_snapshot:
                    await conn.execute("SELECT take_inventory_snapshot(%s)", (today,))
                    last_snapshot = today
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("housekeeping run failed")
        await asyncio.sleep(interval_seconds)
