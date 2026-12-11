"""Flash sales, product reviews and back-in-stock alerts."""
from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query

from ..deps import Conn, Registry
from ..errors import ApiError
from ..schemas import ReviewRequest, StockAlertRequest
from ..services import accounts, engagement
from .accounts import CustomerId

router = APIRouter(prefix="/api", tags=["engagement"])


async def optional_customer(conn: Conn, authorization: str | None) -> str | None:
    """Signed-in customer if a valid token was sent; anonymous otherwise (never 401)."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    try:
        return await accounts.session_customer(conn, authorization[7:].strip())
    except ApiError:
        return None


@router.get("/flash-sales", summary="Running flash sales at a branch, soonest-ending first")
async def flash_sales(conn: Conn, registry: Registry, branch_id: int | None = None,
                      limit: int = Query(24, ge=1, le=48)):
    return await engagement.flash_sales_page(conn, registry, branch_id, limit)


@router.get("/products/{id_or_slug}/reviews", summary="Published reviews with the rating summary")
async def product_reviews(id_or_slug: str, conn: Conn, limit: int = Query(10, ge=1, le=50),
                          offset: int = Query(0, ge=0), sort: Literal["recent", "high", "low"] = "recent",
                          authorization: Annotated[str | None, Header()] = None):
    customer = await optional_customer(conn, authorization)
    return await engagement.reviews(conn, id_or_slug, customer, limit, offset, sort)


@router.post("/products/{id_or_slug}/reviews", summary="Write or update your review (buyers only)")
async def write_review(id_or_slug: str, body: ReviewRequest, conn: Conn, customer_id: CustomerId):
    return await engagement.save_review(conn, id_or_slug, customer_id, body.rating, body.title, body.body)


@router.delete("/products/{id_or_slug}/reviews", status_code=204, summary="Delete your review")
async def delete_review(id_or_slug: str, conn: Conn, customer_id: CustomerId):
    await engagement.delete_review(conn, id_or_slug, customer_id)


@router.post("/products/{id_or_slug}/stock-alert", status_code=201, summary="WhatsApp me when it's back in stock")
async def stock_alert(id_or_slug: str, body: StockAlertRequest, conn: Conn,
                      authorization: Annotated[str | None, Header()] = None):
    customer = await optional_customer(conn, authorization)
    return await engagement.create_stock_alert(conn, id_or_slug, body.branch_id, body.phone, customer)
