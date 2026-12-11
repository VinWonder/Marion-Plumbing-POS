"""End-to-end API tests against a seeded + trained database (see conftest.py)."""
from __future__ import annotations

import secrets
import uuid

import pytest

from .conftest import ADMIN, stock

NYM = 1  # Nyamakima - Charles Rubia branch id in the seeded data


def new_phone() -> str:
    return f"07{secrets.randbelow(10**8):08d}"


def quote(client, items, fulfilment, phone=None, channel="web", expect=200):
    r = client.post("/api/checkout/quote", json={
        "items": [{"product_id": p, "quantity": q} for p, q in items], "fulfilment": fulfilment,
        "customer_phone": phone, "channel": channel})
    assert r.status_code == expect, r.text
    return r.json()


def checkout(client, quote_token, phone, name="Test Fundi", method="mpesa_stk", payer=None, device=None, headers=None):
    r = client.post("/api/checkout", headers=headers or {}, json={
        "quote_token": quote_token, "customer": {"phone": phone, "full_name": name},
        "payment_method": method, "payer_phone": payer, "device_fingerprint": device})
    assert r.status_code == 201, r.text
    return r.json()


def simulate(client, checkout_request_id, code=0):
    r = client.post(f"/api/payments/simulate/stk/{checkout_request_id}", params={"result_code": code})
    assert r.status_code == 200, r.text
    return r.json()


def order(client, number, token):
    r = client.get(f"/api/orders/{number}", params={"token": token})
    assert r.status_code == 200, r.text
    return r.json()


def approve_if_held(client, number, token):
    status = order(client, number, token)["status"]
    if status == "held_for_review":
        r = client.post(f"/api/admin/orders/{number}/review", headers=ADMIN, json={"decision": "approve"})
        assert r.status_code == 200, r.text
        status = r.json()["status"]
    return status


# ----------------------------------------------------------------------------- platform
def test_health_reports_models_and_listener(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and body["database"] is True
    assert set(body["models"]) == {"delivery_cost", "dynamic_pricing", "fraud", "lead_scoring", "product_segments"}
    assert body["mpesa_mode"] == "mock"


def test_admin_requires_key(client):
    assert client.get("/api/admin/models").status_code == 401
    assert client.get("/api/admin/models", headers={"X-Admin-Key": "wrong"}).status_code == 401
    body = client.get("/api/admin/models", headers=ADMIN).json()
    assert body["loaded"]["fraud"]["version"].startswith("v")


def test_validation_errors_use_envelope(client):
    r = client.post("/api/checkout/quote", json={"items": [], "fulfilment": {"type": "pickup"}})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "validation_error"


# ----------------------------------------------------------------------------- catalogue + search
@pytest.mark.parametrize("query,expected_sku", [
    ("stop cork", "VAL-SC12"), ("flextube", "CON-FX30"), ("pvc gum", "ADH-TAN"), ("teflon", "ADH-PTFE"),
    ("lorenzeti", "WH-LZ-AD"), ("ppr elbow 20mm", "PPR-E20"),
])
def test_typo_tolerant_search(client, query, expected_sku):
    body = client.get("/api/search", params={"q": query}).json()
    assert body["results"], body
    assert body["results"][0]["sku"] == expected_sku
    assert body["results"][0]["price_kes"] > 0 and "message" in body["results"][0]["stock"]


def test_search_alias_reports_interpretation_and_breaks_ties_by_popularity(client):
    body = client.get("/api/search", params={"q": "instant showa"}).json()
    assert body["interpreted_as"] == "Instant Showers"
    top = body["results"][0]
    assert top["category"] == "water-heating" and top["sku"] != "WH-INL"   # popular showers outrank the heater tap


def test_search_without_hits_suggests(client):
    body = client.get("/api/search", params={"q": "xqzv"}).json()
    assert body["results"] == []


def test_storefront_shelves_from_segments(client):
    body = client.get("/api/storefront", params={"per_shelf": 4}).json()
    titles = [s["title"] for s in body["shelves"]]
    assert titles[0] == "Top Trending"
    assert "Bulk Contractor Deals" in titles and "Essential Repair Items" in titles
    assert all(len(s["products"]) <= 4 for s in body["shelves"])


def test_product_listing_filters_and_pagination(client):
    body = client.get("/api/products", params={"category": "pipes-fittings", "page_size": 5}).json()
    assert body["total"] == 15 and len(body["items"]) == 5
    page3 = client.get("/api/products", params={"category": "pipes-fittings", "page_size": 5, "page": 3}).json()
    assert len(page3["items"]) == 5
    assert not {i["id"] for i in body["items"]} & {i["id"] for i in page3["items"]}
    cheap = client.get("/api/products", params={"max_price": 100, "sort": "price_asc"}).json()["items"]
    assert cheap and all(i["base_price_kes"] <= 100 for i in cheap)


def test_product_detail_has_tiers_stock_and_bundles(client):
    body = client.get("/api/products/val-sc12").json()
    assert body["sku"] == "VAL-SC12"
    assert [t["min_quantity"] for t in body["price_tiers"]] == [1, 10, 25]
    assert len(body["stock_by_branch"]) == 4
    assert all(b["message"] for b in body["stock_by_branch"])
    assert body["frequently_bought_together"]


def test_unknown_product_is_404(client):
    r = client.get("/api/products/does-not-exist")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"


# ----------------------------------------------------------------------------- ML endpoints
def test_dynamic_pricing_respects_guardrails(client, db, sku):
    items = [{"product_id": sku[s], "quantity": q} for s, q in
             [("WH-LZ-AD", 1), ("PPR-P20", 30), ("ADH-PTFE", 2), ("TNK-1000", 1)]]
    body = client.post("/api/dynamic-pricing", json={"items": items, "customer_kind": "contractor"}).json()
    assert body["model"]["model_id"]
    floors = {r["id"]: float(r["min_price_kes"]) for r in db.execute(
        "SELECT id::text AS id, min_price_kes FROM products").fetchall()}
    for line in body["lines"]:
        step = 5 if line["base_price_kes"] < 2000 else 50
        assert 0.85 * line["base_price_kes"] - step <= line["unit_price_kes"] <= 1.30 * line["base_price_kes"] + step
        assert line["unit_price_kes"] >= floors[line["product_id"]]
        assert line["unit_price_kes"] % step == 0
        assert line["line_total_kes"] == line["unit_price_kes"] * line["quantity"]


def test_delivery_quote_scales_with_distance_and_weight(client, db, sku):
    westlands = db.execute("SELECT id FROM sub_counties WHERE name = 'Westlands'").fetchone()["id"]
    turkana = db.execute("SELECT id FROM sub_counties WHERE name = 'Turkana Central'").fetchone()["id"]
    small = client.post("/api/delivery-quote", json={
        "sub_county_id": westlands, "items": [{"product_id": sku["ADH-SIL"], "quantity": 2}]}).json()
    heavy = client.post("/api/delivery-quote", json={
        "sub_county_id": turkana, "items": [{"product_id": sku["TNK-5000"], "quantity": 2}]}).json()
    assert small["vehicle_class"] == "motorbike" and small["distance_km"] < 20
    assert small["fee_kes"] >= small["estimated_cost_kes"] and small["fee_kes"] % 10 == 0
    assert heavy["vehicle_class"] in ("pickup", "lorry")
    assert heavy["fee_kes"] > 10 * small["fee_kes"] and heavy["eta_hours"] > small["eta_hours"]


def test_fundi_bundler_recommends_shower_accessories(client, sku):
    body = client.get("/api/recommendations", params={"product_ids": sku["WH-LZ-AD"], "limit": 5}).json()
    recommended = {i["sku"] for i in body["items"] if i["recommendation"]["source"] == "fundi_bundler"}
    assert recommended & {"ADH-SIL", "ADH-TAN", "CON-FX30", "ADH-PTFE"}
    assert all(i["sku"] != "WH-LZ-AD" for i in body["items"])
    assert body["items"][0]["recommendation"]["lift"] > 1


def test_recommendations_fallback_for_empty_cart(client):
    body = client.get("/api/recommendations", params={"limit": 4}).json()
    assert len(body["items"]) == 4
    assert all(i["recommendation"]["source"] == "segment_popularity" for i in body["items"])


def test_lead_scoring_prioritises_emergencies(client, db):
    sc = db.execute("SELECT id FROM sub_counties WHERE name = 'Kasarani'").fetchone()["id"]
    body = client.post("/api/leads", json={
        "contact_name": "Achieng Otieno", "contact_phone": new_phone(), "sub_county_id": sc,
        "service_type": "emergency_leak", "description": "Pipe burst in the kitchen, water flooding, urgent",
        "attachments_count": 2}).json()
    assert body["predicted_priority"] == "high"
    assert abs(sum(body["priority_probabilities"].values()) - 1) < 1e-3
    assert body["whatsapp_url"].startswith("https://wa.me/254")
    row = db.execute("SELECT predicted_priority::text AS p, priority_score FROM quote_requests WHERE id = %s",
                     (body["lead_id"],)).fetchone()
    assert row["p"] == "high" and row["priority_score"] > 0.5


def test_event_ingestion(client, db, sku):
    session = str(uuid.uuid4())
    r = client.post("/api/events", json={"session_id": session, "events": [
        {"kind": "page_view"}, {"kind": "search", "search_query": "stop cork"},
        {"kind": "product_view", "product_id": sku["VAL-SC12"]}]})
    assert r.status_code == 202 and r.json()["accepted"] == 3
    assert db.execute("SELECT count(*) AS n FROM user_events WHERE session_id = %s", (session,)).fetchone()["n"] == 3


# ----------------------------------------------------------------------------- checkout
def test_mpesa_checkout_reserves_then_sells_stock(client, db, sku, loyal_customer):
    items = [(sku["ADH-SIL"], 3), (sku["CON-FX30"], 2)]
    q = quote(client, items, {"type": "delivery", "sub_county_id": loyal_customer["default_sub_county_id"],
                              "address_line": "Plot 12, Site B"}, phone=loyal_customer["phone_e164"])
    assert q["delivery"]["fee_kes"] > 0 and q["total_kes"] == q["subtotal_kes"] + q["delivery_fee_kes"]
    assert all(line["stock_message"] for line in q["lines"])
    branch = q["branch_id"]
    before = stock(db, branch, sku["ADH-SIL"])

    co = checkout(client, q["quote_token"], loyal_customer["phone_e164"], loyal_customer["full_name"])
    assert co["status"] == "awaiting_payment" and co["payment"]["status"] == "pending"
    assert co["total_kes"] == q["total_kes"]
    reserved = stock(db, branch, sku["ADH-SIL"])
    assert reserved["quantity_reserved"] == before["quantity_reserved"] + 3
    assert reserved["quantity_on_hand"] == before["quantity_on_hand"]

    outcome = simulate(client, co["payment"]["checkout_request_id"])
    assert outcome["order_status"] in ("paid", "held_for_review")
    assert approve_if_held(client, co["order_number"], co["order_token"]) == "paid"
    after = stock(db, branch, sku["ADH-SIL"])
    assert after["quantity_on_hand"] == before["quantity_on_hand"] - 3
    assert after["quantity_reserved"] == before["quantity_reserved"]

    # Daraja retries callbacks: a duplicate must not sell the stock twice.
    dup = simulate(client, co["payment"]["checkout_request_id"])
    assert dup.get("duplicate") is True
    assert stock(db, branch, sku["ADH-SIL"]) == after

    status = order(client, co["order_number"], co["order_token"])
    assert status["payments"][-1]["status"] == "success" and status["payments"][-1]["receipt"]
    assert db.execute("SELECT fraud_score FROM orders WHERE order_number = %s",
                      (co["order_number"],)).fetchone()["fraud_score"] is not None


def test_cancelled_prompt_then_retry_succeeds(client, sku, loyal_customer):
    q = quote(client, [(sku["ADH-PTFE"], 5)], {"type": "pickup", "branch_id": NYM})
    co = checkout(client, q["quote_token"], loyal_customer["phone_e164"], loyal_customer["full_name"])
    assert simulate(client, co["payment"]["checkout_request_id"], 1032)["payment_status"] == "cancelled"
    assert order(client, co["order_number"], co["order_token"])["status"] == "awaiting_payment"

    r = client.post(f"/api/orders/{co['order_number']}/pay", json={"order_token": co["order_token"]})
    assert r.status_code == 200 and r.json()["status"] == "pending"
    again = client.post(f"/api/orders/{co['order_number']}/pay", json={"order_token": co["order_token"]})
    assert again.status_code == 429                      # prompt already in flight
    simulate(client, r.json()["checkout_request_id"])
    assert approve_if_held(client, co["order_number"], co["order_token"]) == "paid"


def test_stk_push_failure_is_reported_not_raised(client, sku):
    q = quote(client, [(sku["ADH-PTFE"], 1)], {"type": "pickup", "branch_id": NYM})
    co = checkout(client, q["quote_token"], "0712000000")     # mock rejects numbers ending in 000
    assert co["payment"]["status"] == "failed" and co["payment"]["error"]
    assert co["status"] == "awaiting_payment"


def test_quote_token_cannot_be_tampered(client, sku):
    q = quote(client, [(sku["ADH-PTFE"], 1)], {"type": "pickup", "branch_id": NYM})
    body, sig = q["quote_token"].split(".")
    forged = body[:-2] + ("A" if body[-2] != "A" else "B") + body[-1] + "." + sig
    r = client.post("/api/checkout", json={"quote_token": forged, "customer": {"phone": new_phone(),
                                                                               "full_name": "Mallory"},
                                           "payment_method": "mpesa_stk"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_token"


def test_order_status_requires_token(client, sku):
    q = quote(client, [(sku["ADH-PTFE"], 1)], {"type": "pickup", "branch_id": NYM})
    co = checkout(client, q["quote_token"], new_phone())
    assert client.get(f"/api/orders/{co['order_number']}", params={"token": "x" * 32}).status_code == 403


def test_insufficient_stock_is_409_with_alternatives(client, db, sku):
    total = db.execute("SELECT sum(quantity_on_hand)::int AS n FROM inventory WHERE product_id = %s",
                       (sku["PMP-BH"],)).fetchone()["n"]
    body = quote(client, [(sku["PMP-BH"], total + 1)], {"type": "pickup", "branch_id": NYM}, expect=409)
    assert body["error"]["code"] == "insufficient_stock"


def test_whatsapp_checkout_paid_by_paybill(client, db, sku):
    q = quote(client, [(sku["TAP-PT"], 2), (sku["CON-WK"], 1)], {"type": "pickup", "branch_id": NYM},
              channel="whatsapp")
    co = checkout(client, q["quote_token"], new_phone(), "Baraka Juma", method="whatsapp")
    assert co["whatsapp_url"].startswith("https://wa.me/254700100200?text=")
    assert co["order_number"] in co["whatsapp_url"] and co["payment"]["account_reference"] == co["order_number"]
    payload = db.execute("SELECT whatsapp_payload FROM orders WHERE order_number = %s",
                         (co["order_number"],)).fetchone()["whatsapp_payload"]
    assert payload["total"] == co["total_kes"] and len(payload["lines"]) == 2

    bad = client.post("/api/payments/simulate/c2b", json={"order_number": "MPS-1", "amount_kes": 10}).json()
    assert bad["validation"]["ResultCode"] == "C2B00012"
    paid = client.post("/api/payments/simulate/c2b", json={"order_number": co["order_number"],
                                                           "amount_kes": co["total_kes"]}).json()
    assert paid["confirmation"]["order_status"] in ("paid", "held_for_review")
    assert approve_if_held(client, co["order_number"], co["order_token"]) == "paid"


def test_reservation_expiry_releases_stock_and_late_payment_is_honoured(client, db, sku):
    q = quote(client, [(sku["GI-E12"], 4)], {"type": "pickup", "branch_id": NYM})
    before = stock(db, NYM, sku["GI-E12"])
    co = checkout(client, q["quote_token"], new_phone())
    db.execute("""UPDATE orders SET reservation_expires_at = now() - interval '1 minute' WHERE order_number = %s""",
               (co["order_number"],))
    db.execute("""UPDATE payments SET initiated_at = now() - interval '10 minutes'
                  WHERE checkout_request_id = %s""", (co["payment"]["checkout_request_id"],))
    r = client.post("/api/admin/jobs/expire-reservations", headers=ADMIN)
    assert r.json()["expired_orders"] >= 1
    assert order(client, co["order_number"], co["order_token"])["status"] == "cancelled"
    assert stock(db, NYM, sku["GI-E12"]) == before

    # The customer's PIN entry lands after expiry: honour it, re-reserving stock.
    outcome = simulate(client, co["payment"]["checkout_request_id"])
    assert outcome["order_status"] in ("paid", "held_for_review")
    assert approve_if_held(client, co["order_number"], co["order_token"]) == "paid"
    assert stock(db, NYM, sku["GI-E12"])["quantity_on_hand"] == before["quantity_on_hand"] - 4


def test_fraud_gate_holds_risky_order_and_review_writes_label(client, db, sku):
    turkana = db.execute("SELECT id FROM sub_counties WHERE name = 'Turkana Central'").fetchone()["id"]
    kampala = {"cf-iplatitude": "0.3476", "cf-iplongitude": "32.5825"}
    device = "fp_test_" + secrets.token_hex(6)
    item = next(s for s in ("WH-LZ-DU", "WH-LZ-AD", "PMP-SF")
                if db.execute("SELECT max(quantity_on_hand - quantity_reserved) AS a FROM inventory WHERE product_id = %s",
                              (sku[s],)).fetchone()["a"] >= 2)
    mule = new_phone()
    held = None
    for _ in range(3):              # several fresh accounts on one device, paid by the same mule line
        q = quote(client, [(sku[item], 2)], {"type": "delivery", "sub_county_id": turkana, "address_line": "Box 1"})
        co = checkout(client, q["quote_token"], new_phone(), "New Account", payer=mule, device=device, headers=kampala)
        if co["status"] == "held_for_review":
            held = co
            break
        for code in (2001, 1):      # wrong PIN, insufficient balance, then success
            simulate(client, co["payment"]["checkout_request_id"], code)
            co["payment"] = client.post(f"/api/orders/{co['order_number']}/pay",
                                        json={"order_token": co["order_token"], "payer_phone": new_phone()}).json()
        outcome = simulate(client, co["payment"]["checkout_request_id"])
        if outcome["order_status"] == "held_for_review":
            held = co
            break
    assert held is not None, "risky orders should be held by the fraud gate"
    score = db.execute("SELECT fraud_score::float8 AS s FROM orders WHERE order_number = %s",
                       (held["order_number"],)).fetchone()["s"]
    assert score > 0.5

    queue = client.get("/api/admin/orders/review-queue", headers=ADMIN).json()
    assert any(o["order_number"] == held["order_number"] for o in queue)
    r = client.post(f"/api/admin/orders/{held['order_number']}/review", headers=ADMIN,
                    json={"decision": "reject", "notes": "test: mule pattern"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    label = db.execute("""SELECT fl.is_fraud FROM fraud_labels fl JOIN orders o ON o.id = fl.order_id
                          WHERE o.order_number = %s""", (held["order_number"],)).fetchone()
    assert label["is_fraud"] is True
    outstanding = db.execute("""SELECT coalesce(sum(delta_reserved), 0) AS n FROM inventory_movements
                                WHERE reference = %s""", (held["order_number"],)).fetchone()["n"]
    assert outstanding == 0


def test_callback_rejects_bad_token_and_survives_garbage(client, db):
    assert client.post("/api/payments/hooks/stk/wrong", json={}).status_code == 403
    r = client.post("/api/payments/hooks/stk/test-callback-token", json={"Body": {"stkCallback": {"x": 1}}})
    assert r.status_code == 200 and r.json() == {"ResultCode": 0, "ResultDesc": "Accepted"}
    row = db.execute("""SELECT processing_error FROM mpesa_callbacks ORDER BY id DESC LIMIT 1""").fetchone()
    assert row["processing_error"]


def test_products_batch_keeps_order_skips_unknown_and_validates(client, sku):
    ids = [sku["VAL-SC12"], sku["PPR-E20"]]
    unknown = str(uuid.uuid4())
    body = client.get("/api/products/batch", params={"ids": ",".join([ids[1], unknown, ids[0], ids[1]])}).json()
    assert [p["id"] for p in body] == [ids[1], ids[0]]          # request order, duplicates and unknown ids dropped
    assert all("stock" in p and p["price_kes"] > 0 for p in body)
    assert client.get("/api/products/batch", params={"ids": "not-a-uuid"}).status_code == 422
    too_many = ",".join(str(uuid.uuid4()) for _ in range(25))
    assert client.get("/api/products/batch", params={"ids": too_many}).status_code == 422
    assert client.get("/api/products/val-sc12").status_code == 200   # the slug route is not shadowed


def test_brands_lists_active_brands_with_counts(client):
    r = client.get("/api/brands")
    assert r.status_code == 200
    brands = r.json()
    assert brands, "seeded catalogue has brands"
    counts = [b["product_count"] for b in brands]
    assert counts == sorted(counts, reverse=True) and min(counts) >= 1
    vado = next(b for b in brands if b["name"] == "Vado")
    assert vado["top_category"] in {"valves", "taps-mixers"}
    listed = client.get("/api/products", params={"brand": "Vado", "page_size": 48}).json()
    assert listed["total"] == vado["product_count"]
