"""Phase 4: operator analytics endpoints and the dashboard page."""
from __future__ import annotations

import pytest

from .conftest import ADMIN

ANALYTICS = ["/api/admin/analytics/overview", "/api/admin/analytics/ml", "/api/admin/analytics/rules",
             "/api/admin/analytics/segments"]


@pytest.mark.parametrize("path", ANALYTICS)
def test_analytics_requires_admin_key(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"X-Admin-Key": "wrong"}).status_code == 401


def test_overview_kpis_series_and_deltas(client):
    body = client.get("/api/admin/analytics/overview", headers=ADMIN, params={"days": 30}).json()
    assert body["scope"] == {"days": 30, "branch_id": None}
    assert len(body["daily"]) == 30
    days = [d["day"] for d in body["daily"]]
    assert days == sorted(days) and len(set(days)) == 30
    k = body["kpis"]
    for key in ("orders", "paid_orders", "revenue", "held", "cancelled", "aov", "payment_success_rate"):
        assert key in k and key in body["previous"]
    assert k["paid_orders"] <= k["orders"]
    assert k["revenue"] == pytest.approx(sum(d["revenue"] for d in body["daily"]), rel=1e-6, abs=0.01)
    assert sum(d["orders"] for d in body["daily"]) == k["orders"]
    if k["paid_orders"]:
        assert k["aov"] == pytest.approx(k["revenue"] / k["paid_orders"])
    assert sum(c["orders"] for c in body["channels"]) == k["orders"]
    assert len(body["top_products"]) <= 8
    revenues = [p["revenue"] for p in body["top_products"]]
    assert revenues == sorted(revenues, reverse=True)
    assert body["leads"]["high"] <= body["leads"]["leads"]


def test_overview_branch_filter_is_a_subset(client):
    branches = client.get("/api/branches").json()
    everything = client.get("/api/admin/analytics/overview", headers=ADMIN, params={"days": 365}).json()["kpis"]
    per_branch = [client.get("/api/admin/analytics/overview", headers=ADMIN,
                             params={"days": 365, "branch_id": b["id"]}).json()["kpis"] for b in branches]
    assert all(p["orders"] <= everything["orders"] for p in per_branch)
    assert sum(p["orders"] for p in per_branch) <= everything["orders"]


def test_overview_validates_days(client):
    for bad in (0, 366, "abc"):
        r = client.get("/api/admin/analytics/overview", headers=ADMIN, params={"days": bad})
        assert r.status_code == 422
        assert r.json()["error"]["code"]


def test_ml_registry_runs_and_fraud_histogram(client):
    body = client.get("/api/admin/analytics/ml", headers=ADMIN, params={"days": 365}).json()
    names = {m["name"] for m in body["models"]}
    assert {"delivery_cost", "dynamic_pricing", "fraud", "lead_scoring", "fundi_bundler", "product_segments"} <= names
    for m in body["models"]:
        active = [v for v in m["versions"] if v["is_active"]]
        assert len(active) == 1, m["name"]
        assert m["active"]["id"] == active[0]["id"]
        assert all("label" in h and "key" in h for h in m["active"]["headline"])
    fraud = next(m for m in body["models"] if m["name"] == "fraud")
    assert 0 < fraud["review_threshold"] < 1
    assert fraud["top_features"]
    hist = body["fraud_histogram"]
    assert len(hist) == 20 and hist[0]["from"] == 0 and hist[-1]["to"] == 1
    assert all(b["n"] >= 0 for b in hist)
    assert body["runs"] and {r["status"] for r in body["runs"]} <= {"running", "success", "failed"}
    assert all(d["decision"] in ("allow", "review", "block") for d in body["fraud_decisions"])


def test_rules_are_named_filtered_and_sorted(client):
    body = client.get("/api/admin/analytics/rules", headers=ADMIN, params={"sort": "confidence", "limit": 50}).json()
    assert body["model"] and body["model"]["rules"] >= body["total"] > 0
    rules = body["rules"]
    assert 0 < len(rules) <= 50
    assert all(r["if_names"] and r["then_names"] for r in rules)
    conf = [r["confidence"] for r in rules]
    assert conf == sorted(conf, reverse=True)

    strong = client.get("/api/admin/analytics/rules", headers=ADMIN, params={"min_lift": 3}).json()
    assert all(r["lift"] >= 3 for r in strong["rules"])
    assert strong["total"] <= client.get("/api/admin/analytics/rules", headers=ADMIN).json()["total"]

    word = rules[0]["then_names"][0].split()[0]
    hits = client.get("/api/admin/analytics/rules", headers=ADMIN, params={"q": word}).json()["rules"]
    assert hits and all(word.lower() in " ".join(r["if_names"] + r["then_names"]).lower() for r in hits)
    # LIKE metacharacters are matched literally, never as wildcards
    assert client.get("/api/admin/analytics/rules", headers=ADMIN, params={"q": "%%%"}).json()["total"] == 0
    assert client.get("/api/admin/analytics/rules", headers=ADMIN, params={"sort": "name"}).status_code == 422


def test_segments_cover_catalogue_with_known_labels(client, sku):
    rows = client.get("/api/admin/analytics/segments", headers=ADMIN).json()
    assert len(rows) == len({r["sku"] for r in rows})
    assert {r["sku"] for r in rows} <= set(sku)
    labels = {r["segment_label"] for r in rows}
    assert labels <= {"Bulk Contractor Deals", "Essential Repair Items", "Top Trending", "Big-Ticket Upgrades",
                      "Seasonal Picks", "Steady Sellers"}
    assert len(labels) >= 3
    assert all("is_trending" in r["features"] and "trend_score" in r["features"] for r in rows)


def test_dashboard_page_is_served(client):
    r = client.get("/admin.html")
    assert r.status_code == 200
    assert 'src="js/admin/dashboard.js"' in r.text and "noindex" in r.text
    for asset in ("/js/admin/dashboard.js", "/js/admin/charts.js", "/css/admin.css"):
        assert client.get(asset).status_code == 200, asset
