"""Customer accounts: phone + password sign-in, profile, order history and recent delivery addresses.

Every buyer already has a `customers` row (guest checkout upserts by phone). An account is that row
plus a `customer_credentials` row. Sessions are stateless signed tokens; changing the password
changes the token fingerprint, which signs out every other device.

There is no SMS gateway yet, so a phone number that already has guest orders can only be turned
into an account by quoting one of its order numbers. Add an SMS one-time code here before launch.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from typing import Any

from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation

from ..errors import ApiError
from ..schemas import LoginRequest, PasswordChange, ProfileUpdate, RegisterRequest
from .common import sign_payload, verify_payload

SESSION_DAYS = 30
MAX_FAILED = 5
LOCK_MINUTES = 15
_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}

ENSURE_SQL = """
CREATE TABLE IF NOT EXISTS customer_credentials (
    customer_id         uuid PRIMARY KEY REFERENCES customers(id) ON DELETE CASCADE,
    password_hash       text NOT NULL,
    failed_attempts     integer NOT NULL DEFAULT 0,
    locked_until        timestamptz,
    last_login_at       timestamptz,
    password_changed_at timestamptz NOT NULL DEFAULT now(),
    created_at          timestamptz NOT NULL DEFAULT now()
)"""


async def ensure_schema(conn: AsyncConnection) -> None:
    """Databases created before accounts existed get the table on API start-up."""
    await conn.execute(ENSURE_SQL)


# ----------------------------------------------------------------------------- passwords
def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${_hash(password, salt).hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
        return hmac.compare_digest(_hash(password, bytes.fromhex(salt)).hex(), digest)
    except ValueError:
        return False


_DUMMY_HASH = hash_password(secrets.token_urlsafe(12))   # equalises timing for unknown numbers


def _fingerprint(password_hash: str) -> str:
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]


def issue_session(customer_id: str, password_hash: str) -> dict[str, Any]:
    token, expires = sign_payload("session", {"c": customer_id, "f": _fingerprint(password_hash)},
                                  SESSION_DAYS * 86400)
    return {"token": token, "expires_at": expires}


async def session_customer(conn: AsyncConnection, token: str | None) -> str:
    """Customer id for a bearer token, or 401."""
    if not token:
        raise ApiError(401, "unauthorized", "Please sign in")
    try:
        payload = verify_payload("session", token)
    except ApiError:
        raise ApiError(401, "session_expired", "Your session has ended. Please sign in again.") from None
    cur = await conn.execute("SELECT password_hash FROM customer_credentials WHERE customer_id = %s",
                             (payload.get("c"),))
    row = await cur.fetchone()
    if row is None or not hmac.compare_digest(_fingerprint(row["password_hash"]), payload.get("f", "")):
        raise ApiError(401, "session_expired", "Your session has ended. Please sign in again.")
    return payload["c"]


# ----------------------------------------------------------------------------- profile
PROFILE_SQL = """
SELECT c.id::text AS id, c.phone_e164 AS phone, c.full_name, c.email::text AS email, c.kind::text AS kind,
       c.marketing_opt_in, c.default_sub_county_id, sc.name AS default_area, c.created_at,
       (SELECT count(*) FROM orders o WHERE o.customer_id = c.id)::int AS order_count,
       (SELECT coalesce(sum(o.total_kes), 0) FROM orders o
         WHERE o.customer_id = c.id AND o.paid_at IS NOT NULL)::float8 AS total_spent_kes
FROM customers c LEFT JOIN sub_counties sc ON sc.id = c.default_sub_county_id
WHERE c.id = %s"""


async def profile(conn: AsyncConnection, customer_id: str) -> dict[str, Any]:
    cur = await conn.execute(PROFILE_SQL, (customer_id,))
    row = await cur.fetchone()
    if row is None:
        raise ApiError(401, "session_expired", "Your session has ended. Please sign in again.")
    return row


async def _signed_in(conn: AsyncConnection, customer_id: str, password_hash: str) -> dict[str, Any]:
    return {**issue_session(customer_id, password_hash), "customer": await profile(conn, customer_id)}


async def register(conn: AsyncConnection, req: RegisterRequest) -> dict[str, Any]:
    password_hash = await asyncio.to_thread(hash_password, req.password)
    async with conn.transaction():
        cur = await conn.execute("""
            SELECT c.id::text AS id, cc.customer_id IS NOT NULL AS has_account,
                   (SELECT count(*) FROM orders o WHERE o.customer_id = c.id)::int AS orders
            FROM customers c LEFT JOIN customer_credentials cc ON cc.customer_id = c.id
            WHERE c.phone_e164 = %s FOR UPDATE OF c""", (req.phone,))
        existing = await cur.fetchone()
        if existing and existing["has_account"]:
            raise ApiError(409, "account_exists", "This number already has an account. Sign in instead.")
        if existing and existing["orders"]:
            claim = (req.claim_order_number or "").strip().upper()
            cur = await conn.execute("SELECT 1 FROM orders WHERE customer_id = %s AND order_number = %s",
                                     (existing["id"], claim))
            if not claim or await cur.fetchone() is None:
                raise ApiError(409, "claim_required",
                               "This number has placed orders before. Enter one of its order numbers "
                               "(e.g. MPS-100123) to link them to your account.",
                               {"field": "claim_order_number", "provided": bool(claim)})
        try:
            if existing:
                customer_id = existing["id"]
                await conn.execute("""UPDATE customers SET full_name = %s, email = coalesce(%s::citext, email),
                                             marketing_opt_in = %s WHERE id = %s""",
                                   (req.full_name, req.email, req.marketing_opt_in, customer_id))
            else:
                cur = await conn.execute("""
                    INSERT INTO customers (phone_e164, full_name, email, marketing_opt_in)
                    VALUES (%s, %s, %s, %s) RETURNING id::text AS id""",
                                         (req.phone, req.full_name, req.email, req.marketing_opt_in))
                customer_id = (await cur.fetchone())["id"]
        except UniqueViolation:
            raise ApiError(409, "email_taken", "That email is already used by another account.",
                           {"field": "email"}) from None
        await conn.execute("""INSERT INTO customer_credentials (customer_id, password_hash, last_login_at)
                              VALUES (%s, %s, now())""", (customer_id, password_hash))
    return await _signed_in(conn, customer_id, password_hash)


async def login(conn: AsyncConnection, req: LoginRequest) -> dict[str, Any]:
    bad = ApiError(401, "invalid_credentials", "That phone number and password don't match.")
    cur = await conn.execute("""
        SELECT c.id::text AS id, cc.password_hash, cc.locked_until > now() AS locked,
               ceil(extract(epoch FROM cc.locked_until - now()) / 60)::int AS minutes_left
        FROM customers c JOIN customer_credentials cc ON cc.customer_id = c.id
        WHERE c.phone_e164 = %s""", (req.phone,))
    row = await cur.fetchone()
    if row is None:
        await asyncio.to_thread(check_password, req.password, _DUMMY_HASH)
        raise bad
    if row["locked"]:
        raise ApiError(429, "account_locked",
                       f"Too many wrong passwords. Try again in {row['minutes_left']} minute(s).")
    if not await asyncio.to_thread(check_password, req.password, row["password_hash"]):
        await conn.execute("""
            UPDATE customer_credentials
               SET failed_attempts = CASE WHEN failed_attempts + 1 >= %(max)s THEN 0 ELSE failed_attempts + 1 END,
                   locked_until = CASE WHEN failed_attempts + 1 >= %(max)s
                                       THEN now() + make_interval(mins => %(mins)s) END
             WHERE customer_id = %(id)s""", {"max": MAX_FAILED, "mins": LOCK_MINUTES, "id": row["id"]})
        raise bad
    await conn.execute("""UPDATE customer_credentials SET failed_attempts = 0, locked_until = NULL,
                                 last_login_at = now() WHERE customer_id = %s""", (row["id"],))
    return await _signed_in(conn, row["id"], row["password_hash"])


async def update_profile(conn: AsyncConnection, customer_id: str, req: ProfileUpdate) -> dict[str, Any]:
    if req.default_sub_county_id is not None:
        cur = await conn.execute("SELECT 1 FROM sub_counties WHERE id = %s", (req.default_sub_county_id,))
        if await cur.fetchone() is None:
            raise ApiError(422, "validation_error", "Unknown area", {"field": "default_sub_county_id"})
    try:
        await conn.execute("""UPDATE customers SET full_name = %s, email = %s, default_sub_county_id = %s,
                                     marketing_opt_in = %s WHERE id = %s""",
                           (req.full_name, req.email, req.default_sub_county_id, req.marketing_opt_in, customer_id))
    except UniqueViolation:
        raise ApiError(409, "email_taken", "That email is already used by another account.",
                       {"field": "email"}) from None
    return await profile(conn, customer_id)


async def change_password(conn: AsyncConnection, customer_id: str, req: PasswordChange) -> dict[str, Any]:
    cur = await conn.execute("SELECT password_hash FROM customer_credentials WHERE customer_id = %s",
                             (customer_id,))
    row = await cur.fetchone()
    if row is None or not await asyncio.to_thread(check_password, req.current_password, row["password_hash"]):
        raise ApiError(400, "wrong_password", "Your current password is not correct.",
                       {"field": "current_password"})
    new_hash = await asyncio.to_thread(hash_password, req.new_password)
    await conn.execute("""UPDATE customer_credentials SET password_hash = %s, password_changed_at = now()
                          WHERE customer_id = %s""", (new_hash, customer_id))
    # The old token's fingerprint no longer matches: other devices are signed out, this one gets a new token.
    return await _signed_in(conn, customer_id, new_hash)


# ----------------------------------------------------------------------------- history
async def orders(conn: AsyncConnection, customer_id: str, limit: int = 50) -> list[dict[str, Any]]:
    from .checkout import STATUS_MESSAGES          # local import: checkout imports half the app
    from .common import order_token

    cur = await conn.execute("""
        SELECT o.id::text AS id, o.order_number, o.status::text AS status, o.total_kes::float8 AS total_kes,
               o.placed_at, o.paid_at, b.name AS branch_name, sc.name AS delivery_area,
               (SELECT coalesce(sum(quantity), 0) FROM order_items WHERE order_id = o.id)::int AS item_count,
               (SELECT coalesce(json_agg(json_build_object('product_id', p.id, 'sku', p.sku, 'slug', p.slug,
                                                           'name', p.name, 'quantity', oi.quantity)
                                         ORDER BY oi.line_no), '[]'::json)
                  FROM order_items oi JOIN products p ON p.id = oi.product_id WHERE oi.order_id = o.id) AS items
        FROM orders o JOIN branches b ON b.id = o.fulfillment_branch_id
        LEFT JOIN sub_counties sc ON sc.id = o.delivery_sub_county_id
        WHERE o.customer_id = %s ORDER BY o.placed_at DESC LIMIT %s""", (customer_id, limit))
    rows = await cur.fetchall()
    for r in rows:
        r["order_token"] = order_token(r.pop("id"))
        r["status_message"] = STATUS_MESSAGES.get(r["status"], r["status"])
    return rows


async def addresses(conn: AsyncConnection, customer_id: str, limit: int = 5) -> list[dict[str, Any]]:
    """Distinct recent delivery addresses (checkout stores one per delivery order)."""
    cur = await conn.execute("""
        SELECT * FROM (
            SELECT DISTINCT ON (a.sub_county_id, lower(a.address_line))
                   a.id, a.sub_county_id, sc.name AS area, sc.county_id, a.address_line, a.landmark, a.created_at
            FROM customer_addresses a JOIN sub_counties sc ON sc.id = a.sub_county_id
            WHERE a.customer_id = %s AND a.address_line <> 'To be confirmed'
            ORDER BY a.sub_county_id, lower(a.address_line), a.created_at DESC) d
        ORDER BY created_at DESC LIMIT %s""", (customer_id, limit))
    return await cur.fetchall()


async def admin_reset_password(conn: AsyncConnection, raw_phone: str) -> dict[str, Any]:
    """Staff-assisted reset: a temporary password to send the customer (e.g. on WhatsApp after checking
    who they are). Every existing session ends; the customer should change it under Password & sign out."""
    from ..schemas import normalize_phone

    try:
        phone = normalize_phone(raw_phone)
    except ValueError as exc:
        raise ApiError(422, "validation_error", str(exc)) from None
    temporary = "-".join(secrets.token_hex(2) for _ in range(3))           # e.g. 3f9a-07c2-b1d4
    new_hash = await asyncio.to_thread(hash_password, temporary)
    cur = await conn.execute("""
        UPDATE customer_credentials cc SET password_hash = %s, password_changed_at = now(), failed_attempts = 0,
               locked_until = NULL
          FROM customers c WHERE c.id = cc.customer_id AND c.phone_e164 = %s
        RETURNING c.full_name""", (new_hash, phone))
    row = await cur.fetchone()
    if row is None:
        raise ApiError(404, "not_found", "No account for that phone number")
    return {"phone": phone, "full_name": row["full_name"], "temporary_password": temporary}
