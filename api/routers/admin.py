"""Operator endpoints (X-Admin-Key): model registry, fraud review queue, webhook reconciliation."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from ..deps import Conn, require_admin
from ..schemas import ReviewDecision
from ..services import accounts, checkout

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/models")
async def models(request: Request, conn: Conn):
    cur = await conn.execute("""
        SELECT id, name, task::text AS task, version, algorithm, training_rows, is_active, trained_at, metrics
        FROM ml_models ORDER BY name, trained_at DESC""")
    registry = request.app.state.registry
    return {"loaded": registry.versions(), "load_errors": registry.errors, "registry": await cur.fetchall()}


@router.post("/models/reload", summary="Hot-swap to the currently active model versions")
async def reload_models(request: Request, conn: Conn):
    return {"loaded": await request.app.state.registry.load(conn), "load_errors": request.app.state.registry.errors}


@router.get("/orders/review-queue")
async def review_queue(conn: Conn, limit: int = Query(50, ge=1, le=200)):
    cur = await conn.execute("""
        SELECT o.order_number, o.status_reason, o.fraud_score::float8 AS fraud_score, o.total_kes::float8 AS total_kes,
               o.placed_at, o.paid_at, c.full_name, c.phone_e164,
               (SELECT output FROM ml_predictions mp WHERE mp.entity_type = 'order' AND mp.entity_id = o.id::text
                  AND mp.output ? 'signals' ORDER BY mp.created_at DESC LIMIT 1) AS last_fraud_assessment
        FROM orders o JOIN customers c ON c.id = o.customer_id
        WHERE o.status = 'held_for_review' ORDER BY o.placed_at LIMIT %s""", (limit,))
    return await cur.fetchall()


@router.post("/orders/{order_number}/review", summary="Approve or reject a held order (writes a fraud label)")
async def review(order_number: str, body: ReviewDecision, conn: Conn):
    return await checkout.review_order(conn, order_number.upper(), body.decision, body.notes)


@router.post("/jobs/expire-reservations", summary="Run the reservation-expiry job now (normally every minute)")
async def run_expiry(request: Request):
    return {"expired_orders": await checkout.expire_reservations(request.app.state.pool)}


@router.get("/payments/unprocessed-callbacks", summary="Webhook payloads that failed processing")
async def unprocessed(conn: Conn, limit: int = Query(50, ge=1, le=500)):
    cur = await conn.execute("""
        SELECT id, checkout_request_id, processing_error, received_at, payload
        FROM mpesa_callbacks WHERE processed_at IS NULL ORDER BY received_at DESC LIMIT %s""", (limit,))
    return await cur.fetchall()


@router.post("/customers/{phone}/reset-password",
             summary="Branch staff: set a one-off temporary password for a customer who forgot theirs")
async def reset_customer_password(phone: str, conn: Conn):
    return await accounts.admin_reset_password(conn, phone)
