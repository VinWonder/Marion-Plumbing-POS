"""Catalogue, search, storefront, stock and recommendation endpoints."""
from __future__ import annotations

import asyncio
import json
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from ..deps import Conn, Registry
from ..errors import ApiError
from ..services import catalog

router = APIRouter(prefix="/api", tags=["catalog"])


@router.get("/categories")
async def get_categories(conn: Conn):
    return await catalog.categories(conn)


@router.get("/brands", summary="Brands that have active products, with product counts")
async def get_brands(conn: Conn):
    return await catalog.brands(conn)


@router.get("/branches")
async def get_branches(conn: Conn):
    return await catalog.branches(conn)


@router.get("/locations", summary="Counties and delivery sub-counties for address pickers")
async def get_locations(conn: Conn):
    return await catalog.locations(conn)


@router.get("/storefront", summary="Home-page shelves driven by K-Means segments")
async def get_storefront(conn: Conn, registry: Registry, per_shelf: int = Query(8, ge=1, le=24),
                         branch_id: int | None = None):
    return await catalog.storefront(conn, registry, per_shelf, branch_id)


@router.get("/search", summary="Typo-tolerant search ('stop cork' -> Stop Cock, 'flextube' -> Flexible Connector)")
async def search(conn: Conn, registry: Registry, q: str = Query(min_length=2, max_length=80),
                 limit: int = Query(12, ge=1, le=48), category: str | None = None, branch_id: int | None = None):
    return await catalog.search(conn, registry, q, limit, category, branch_id)


@router.get("/products")
async def list_products(conn: Conn, registry: Registry, category: str | None = None, segment: str | None = None,
                        brand: str | None = None, min_price: float | None = Query(None, ge=0),
                        max_price: float | None = Query(None, ge=0), in_stock: bool = False,
                        sort: Literal["popular", "price_asc", "price_desc", "name", "newest"] = "popular",
                        page: int = Query(1, ge=1), page_size: int = Query(24, ge=1, le=48),
                        branch_id: int | None = None):
    return await catalog.list_products(conn, registry, category=category, segment=segment, brand=brand,
                                       min_price=min_price, max_price=max_price, in_stock=in_stock, sort=sort,
                                       page=page, page_size=page_size, branch_id=branch_id)


@router.get("/products/batch", summary="Live cards for specific products (e.g. recently viewed), in request order")
async def products_batch(conn: Conn, registry: Registry,
                         ids: str = Query(..., description="Comma-separated product UUIDs (max 24)"),
                         branch_id: int | None = None):
    try:
        wanted = list(dict.fromkeys(str(UUID(p.strip())) for p in ids.split(",") if p.strip()))
    except ValueError:
        raise ApiError(422, "validation_error", "ids must be comma-separated UUIDs") from None
    if not 1 <= len(wanted) <= 24:
        raise ApiError(422, "validation_error", "Send between 1 and 24 product ids")
    return await catalog.products_by_ids(conn, registry, wanted, branch_id)


@router.get("/products/{id_or_slug}")
async def product_detail(id_or_slug: str, conn: Conn, registry: Registry, branch_id: int | None = None):
    return await catalog.product_detail(conn, registry, id_or_slug, branch_id)


@router.get("/products/{id_or_slug}/stock", summary="Per-branch availability with countdown copy")
async def product_stock(id_or_slug: str, conn: Conn):
    pid = await catalog.resolve_product_id(conn, id_or_slug)
    return {"product_id": pid, "branches": await catalog.product_stock(conn, pid)}


@router.get("/recommendations", summary="Fundi Bundler: frequently bought together for a cart")
async def recommendations(conn: Conn, registry: Registry,
                          product_ids: str = Query("", description="Comma-separated product UUIDs in the cart"),
                          limit: int = Query(6, ge=1, le=20), branch_id: int | None = None):
    try:
        ids = [str(UUID(p.strip())) for p in product_ids.split(",") if p.strip()]
    except ValueError:
        raise ApiError(422, "validation_error", "product_ids must be comma-separated UUIDs") from None
    if len(ids) > 50:
        raise ApiError(422, "validation_error", "At most 50 product ids")
    return await catalog.recommendations(conn, registry, ids, limit, branch_id)


@router.get("/inventory/stream", summary="Server-Sent Events: live stock changes for countdown badges")
async def inventory_stream(request: Request, product_ids: str = Query("", description="Optional comma-separated filter")):
    wanted = {p.strip().lower() for p in product_ids.split(",") if p.strip()}
    broadcaster = request.app.state.broadcaster
    queue = broadcaster.subscribe()

    async def events():
        try:
            yield "retry: 5000\n: connected\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ": keep-alive\n\n"
                    continue
                if wanted and event["product_id"].lower() not in wanted:
                    continue
                yield f"event: stock\ndata: {json.dumps(event)}\n\n"
        finally:
            broadcaster.unsubscribe(queue)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
