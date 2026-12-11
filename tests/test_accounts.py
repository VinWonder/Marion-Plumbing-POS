"""Customer accounts: register, sign in, lockout, session invalidation, claiming guest orders."""
from __future__ import annotations

import random

import pytest

A = "/api/account"


def _phone() -> str:
    return "079" + "".join(random.choices("0123456789", k=7))


@pytest.fixture()
def fresh(db):
    phone = _phone()
    yield phone
    db.execute("DELETE FROM customers WHERE phone_e164 = %s AND NOT EXISTS "
               "(SELECT 1 FROM orders o WHERE o.customer_id = customers.id)", ("+254" + phone[1:],))


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_register_login_profile_and_password_change(client, fresh):
    assert client.post(f"{A}/register", json={"phone": fresh, "full_name": "Test Fundi", "password": "short"}).status_code == 422
    r = client.post(f"{A}/register", json={"phone": fresh, "full_name": "Test Fundi", "password": "goodpass123"})
    assert r.status_code == 201, r.text
    token = r.json()["token"]
    assert r.json()["customer"]["phone"] == "+254" + fresh[1:]

    dup = client.post(f"{A}/register", json={"phone": fresh, "full_name": "X Y", "password": "goodpass123"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "account_exists"

    assert client.get(f"{A}/me").status_code == 401
    assert client.get(f"{A}/me", headers=_auth("garbage.token")).status_code == 401
    me = client.get(f"{A}/me", headers=_auth(token)).json()
    assert me["full_name"] == "Test Fundi" and me["order_count"] == 0 and me["kind"] == "retail"

    upd = client.post(f"{A}/me", headers=_auth(token), json={"full_name": "Test Fundi Two", "email": None,
                                                              "marketing_opt_in": True})
    assert upd.status_code == 200 and upd.json()["full_name"] == "Test Fundi Two"

    assert client.post(f"{A}/login", json={"phone": fresh, "password": "nope"}).status_code == 401
    assert client.post(f"{A}/login", json={"phone": fresh, "password": "goodpass123"}).status_code == 200

    wrong = client.post(f"{A}/password", headers=_auth(token), json={"current_password": "x", "new_password": "newpass4567"})
    assert wrong.status_code == 400
    r = client.post(f"{A}/password", headers=_auth(token), json={"current_password": "goodpass123",
                                                                  "new_password": "newpass4567"})
    assert r.status_code == 200
    assert client.get(f"{A}/me", headers=_auth(token)).status_code == 401          # old sessions end
    assert client.get(f"{A}/me", headers=_auth(r.json()["token"])).status_code == 200


def test_repeated_wrong_passwords_lock_the_account(client, fresh):
    client.post(f"{A}/register", json={"phone": fresh, "full_name": "Lock Test", "password": "goodpass123"})
    for _ in range(5):
        assert client.post(f"{A}/login", json={"phone": fresh, "password": "wrong"}).status_code == 401
    r = client.post(f"{A}/login", json={"phone": fresh, "password": "goodpass123"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "account_locked"


def test_guest_orders_need_an_order_number_to_claim(client, db, loyal_customer):
    phone = loyal_customer["phone_e164"]
    row = db.execute("""SELECT c.id, o.order_number FROM customers c JOIN orders o ON o.customer_id = c.id
                        WHERE c.phone_e164 = %s ORDER BY o.placed_at DESC LIMIT 1""", (phone,)).fetchone()
    db.execute("DELETE FROM customer_credentials WHERE customer_id = %s", (row["id"],))
    body = {"phone": phone, "full_name": loyal_customer["full_name"], "password": "goodpass123"}
    try:
        r = client.post(f"{A}/register", json=body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "claim_required"
        r = client.post(f"{A}/register", json={**body, "claim_order_number": "MPS-1"})
        assert r.json()["error"]["details"]["provided"] is True
        r = client.post(f"{A}/register", json={**body, "claim_order_number": row["order_number"].lower()})
        assert r.status_code == 201, r.text
        auth = _auth(r.json()["token"])
        orders = client.get(f"{A}/orders", headers=auth).json()
        assert orders and orders[0]["order_number"] == row["order_number"]
        assert all(o["items"] and o["order_token"] for o in orders)
        # The order token from the account works on the public status endpoint.
        status = client.get(f"/api/orders/{orders[0]['order_number']}", params={"token": orders[0]["order_token"]})
        assert status.status_code == 200
        assert isinstance(client.get(f"{A}/addresses", headers=auth).json(), list)
    finally:
        db.execute("DELETE FROM customer_credentials WHERE customer_id = %s", (row["id"],))
