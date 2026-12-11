"""Customer accounts: register, sign in, profile, password, order history, recent addresses."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query

from ..deps import Conn
from ..schemas import LoginRequest, PasswordChange, ProfileUpdate, RegisterRequest
from ..services import accounts

router = APIRouter(prefix="/api/account", tags=["accounts"])


async def current_customer(conn: Conn, authorization: Annotated[str | None, Header()] = None) -> str:
    token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
    return await accounts.session_customer(conn, token)


CustomerId = Annotated[str, Depends(current_customer)]


@router.post("/register", status_code=201, summary="Create an account (phone + password) and sign in")
async def register(body: RegisterRequest, conn: Conn):
    return await accounts.register(conn, body)


@router.post("/login", summary="Sign in with phone + password")
async def login(body: LoginRequest, conn: Conn):
    return await accounts.login(conn, body)


@router.get("/me", summary="The signed-in customer's profile")
async def me(conn: Conn, customer_id: CustomerId):
    return await accounts.profile(conn, customer_id)


@router.post("/me", summary="Update name, email, default area and marketing preference")
async def update_me(body: ProfileUpdate, conn: Conn, customer_id: CustomerId):
    return await accounts.update_profile(conn, customer_id, body)


@router.post("/password", summary="Change password (signs out other devices, returns a new token)")
async def change_password(body: PasswordChange, conn: Conn, customer_id: CustomerId):
    return await accounts.change_password(conn, customer_id, body)


@router.get("/orders", summary="Orders placed with this phone number, newest first")
async def my_orders(conn: Conn, customer_id: CustomerId, limit: int = Query(50, ge=1, le=100)):
    return await accounts.orders(conn, customer_id, limit)


@router.get("/addresses", summary="Recent distinct delivery addresses")
async def my_addresses(conn: Conn, customer_id: CustomerId):
    return await accounts.addresses(conn, customer_id)
