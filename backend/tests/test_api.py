import os
import sys

import pytest

os.environ["APP_ENV"] = "test"
os.environ["DB_BACKEND"] = "json"
os.environ["DATABASE_URL"] = ""
os.environ["DIRECT_URL"] = ""
os.environ["LOAD_ML_ON_STARTUP"] = "false"
os.environ["RUN_ML_EVAL_ON_STARTUP"] = "false"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app as app_module
import database as database_module
from ml_model import rec_system


def test_storefront_cors(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000")
    client = app_module.create_app().test_client()
    origin = "https://shoprecs.vercel.app"
    response = client.options("/api/auth/login", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "Content-Type",
    })
    assert response.headers["Access-Control-Allow-Origin"] == origin
    assert "POST" in response.headers["Access-Control-Allow-Methods"]
    unrelated = client.options("/api/auth/login", headers={"Origin": "https://other.vercel.app"})
    assert "Access-Control-Allow-Origin" not in unrelated.headers


@pytest.fixture
def client(tmp_path, monkeypatch):
    database_module.db.data_dir = str(tmp_path)
    os.makedirs(database_module.db.data_dir, exist_ok=True)

    sample_product = {
        "product_id": "P001",
        "product_name": "Sample Product",
        "category": "Electronics|Audio",
        "discounted_price": "499",
        "rating": 4.5,
        "img_link": "https://example.com/p1.png",
    }
    database_module.db.insert_one("products", sample_product)

    monkeypatch.setattr(app_module.rec_system, "load_and_preprocess", lambda *args, **kwargs: True)
    monkeypatch.setattr(app_module.rec_system, "get_metrics", lambda: {"n_items": 1, "n_users": 0, "n_interactions": 0, "model_type": "test"})
    monkeypatch.setattr(rec_system, "get_product_details", lambda product_id: sample_product if product_id == "P001" else None)
    monkeypatch.setattr(rec_system, "get_similar_products", lambda product_id, limit=5: [])

    # Force experiment variant to 'hybrid' so our mocked get_user_recommendations is used
    import api.services as _svc
    monkeypatch.setattr(_svc, "EXPERIMENT_ENABLED", False)
    monkeypatch.setattr(_svc, "get_popularity_recommendations", lambda num_recs=8: [])
    monkeypatch.setattr(
        rec_system,
        "get_user_recommendations",
        lambda user_id, num_recs=5, seed_product_ids=None: [
            {"product_id": "P001", "category": "Electronics", "rec_strategy": "popularity_baseline", "product_name": "Sample Product"},
            {"product_id": "P002", "category": "Books", "rec_strategy": "popularity_baseline", "product_name": "Book Product"},
        ][:num_recs],
    )

    app = app_module.create_app()
    app.config["TESTING"] = True
    return app.test_client()


def auth_headers(client):
    client.post("/api/auth/signup", json={"username": "testuser", "email": "test@example.com", "password": "secret1"})
    response = client.post("/api/auth/login", json={"email": "test@example.com", "password": "secret1"})
    token = response.get_json()["token"]
    return {"Authorization": f"Bearer {token}"}


def test_signup_login_and_preferences_flow(client):
    signup_response = client.post(
        "/api/auth/signup",
        json={"username": "alice", "email": "alice@example.com", "password": "secret1"},
    )
    assert signup_response.status_code == 201

    login_response = client.post("/api/auth/login", json={"email": "alice@example.com", "password": "secret1"})
    assert login_response.status_code == 200
    token = login_response.get_json()["token"]

    prefs_response = client.put(
        "/api/preferences",
        json={"categories": ["Electronics"], "price_range": "mid"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert prefs_response.status_code == 200
    assert prefs_response.get_json()["categories"] == ["Electronics"]


def test_cart_and_checkout_flow(client):
    headers = auth_headers(client)

    add_response = client.post("/api/cart", json={"product_id": "P001", "quantity": 2}, headers=headers)
    assert add_response.status_code == 201

    cart_response = client.get("/api/cart", headers=headers)
    cart_payload = cart_response.get_json()
    assert cart_payload["count"] == 2
    assert cart_payload["subtotal"] == 998.0

    checkout_response = client.post(
        "/api/checkout",
        json={"address": "221B Baker Street", "payment_method": "card"},
        headers=headers,
    )
    assert checkout_response.status_code == 200
    assert checkout_response.get_json()["order"]["status"] == "confirmed"


def test_recommendations_respect_preferences(client):
    headers = auth_headers(client)
    client.put("/api/preferences", json={"categories": ["Electronics"], "price_range": "any"}, headers=headers)

    response = client.get("/api/recommendations?limit=5", headers=headers)
    payload = response.get_json()

    assert response.status_code == 200
    assert len(payload) == 1
    assert payload[0]["product_id"] == "P001"


def test_login_returns_refresh_token_and_refresh_works(client):
    client.post("/api/auth/signup", json={"username": "ref", "email": "ref@example.com", "password": "secret1"})
    login = client.post("/api/auth/login", json={"email": "ref@example.com", "password": "secret1"}).get_json()
    assert login["refresh_token"]
    assert login["access_token"] == login["token"]

    refreshed = client.post("/api/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert refreshed.status_code == 200
    new_access = refreshed.get_json()["access_token"]

    # The freshly minted access token works on a protected route.
    prefs = client.get("/api/preferences", headers={"Authorization": f"Bearer {new_access}"})
    assert prefs.status_code == 200


def test_refresh_token_cannot_be_used_as_access_token(client):
    client.post("/api/auth/signup", json={"username": "typ", "email": "typ@example.com", "password": "secret1"})
    login = client.post("/api/auth/login", json={"email": "typ@example.com", "password": "secret1"}).get_json()

    resp = client.get("/api/preferences", headers={"Authorization": f"Bearer {login['refresh_token']}"})
    assert resp.status_code == 401


def test_refresh_fails_after_password_reset(client, monkeypatch):
    client.post("/api/auth/signup", json={"username": "rot", "email": "rot@example.com", "password": "secret1"})
    login = client.post("/api/auth/login", json={"email": "rot@example.com", "password": "secret1"}).get_json()
    old_refresh = login["refresh_token"]

    # Obtain a dev reset code and reset the password (bumps token_version).
    monkeypatch.setattr("api.auth_routes.send_reset_email", lambda email, code: (False, "no smtp"))
    code = client.post("/api/auth/forget-password", json={"email": "rot@example.com"}).get_json()["reset_code"]
    reset = client.post(
        "/api/auth/reset-password",
        json={"email": "rot@example.com", "code": code, "new_password": "secret2"},
    )
    assert reset.status_code == 200

    # The old refresh token is now invalid (token_version advanced).
    resp = client.post("/api/auth/refresh", json={"refresh_token": old_refresh})
    assert resp.status_code == 401


def test_logout_succeeds(client):
    headers = auth_headers(client)
    resp = client.post("/api/auth/logout", headers=headers)
    assert resp.status_code == 200


def test_response_has_request_id_header(client):
    resp = client.get("/api/products")
    assert resp.status_code == 200
    assert resp.headers.get("X-Request-ID")


def test_response_has_security_headers(client):
    resp = client.get("/api/products")
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("Referrer-Policy") == "no-referrer"
    assert "max-age=" in (resp.headers.get("Strict-Transport-Security") or "")
    assert resp.headers.get("Content-Security-Policy")


def test_password_reset_returns_dev_code_when_smtp_unavailable(client, monkeypatch):
    client.post("/api/auth/signup", json={"username": "reset", "email": "reset@example.com", "password": "secret1"})
    monkeypatch.setattr("api.auth_routes.send_reset_email", lambda email, code: (False, "missing smtp"))

    response = client.post("/api/auth/forget-password", json={"email": "reset@example.com"})
    payload = response.get_json()

    assert response.status_code == 200
    assert payload["reset_code"].isdigit()


def test_empty_store_uses_bundled_catalog(client):
    database_module.db.delete_many("products", {})
    first = client.get("/api/products?paginate=1&limit=2").get_json()
    assert first["total"] == 25612
    second = client.get("/api/products?offset=1&limit=1").get_json()
    assert second == first["items"][1:]
    product = second[0]
    assert client.get("/api/products/" + product["product_id"]).get_json() == product
    assert not database_module.db.find("products", {})


def test_filter_miss_does_not_replace_existing_catalog(client):
    assert client.get("/api/products?q=absent&paginate=1").get_json() == {"items": [], "total": 0}
    assert client.get("/api/products?offset=1").get_json() == []
    assert client.get("/api/products?q=sample&category=Electronics").get_json()[0]["product_id"] == "P001"


def test_serving_recommendations(client, monkeypatch):
    from ml import service
    from api import ml_routes
    model = service.load_serving()
    monkeypatch.setattr(service, "get_recommender", lambda: model)
    monkeypatch.setattr(ml_routes, "_get_v2", lambda: model)
    assert client.get("/api/ml/health").get_json()["model_loaded"]
    assert client.get("/api/ml/metrics").get_json()["ndcg_at_10"] > 0
    demo = client.get("/api/ml/v2/recommend/42?k=4").get_json()
    assert demo["strategy"] == "als_hybrid" and len(demo["results"]) == 4
    headers = auth_headers(client)
    url = "/api/recommendations?limit=8"
    cold = client.get(url, headers=headers).get_json()
    assert cold[0]["rec_strategy"] == "popular_by_section"
    seed = cold[0]["product_id"]
    assert client.post("/api/interactions", headers=headers, json={"product_id": seed}).status_code == 201
    recs = client.get(url, headers=headers).get_json()
    assert len(recs) == 8
    assert all(r["rec_strategy"] == "als_seed_foldin" and r["product_id"] != seed for r in recs)
    from departments import department_ids
    audio = client.get("/api/recommendations?section=audio&limit=8", headers=headers).get_json()
    assert len(audio) == 8
    assert all(r["product_id"] in department_ids("audio") and r["rec_strategy"] == "als_seed_foldin" for r in audio)
    client.put("/api/preferences", json={"categories": ["Audio"]}, headers=headers)
    personalized = client.get(url, headers=headers).get_json()
    assert len(personalized) == 8
    assert all(r["product_id"] in department_ids("audio") and r["rec_strategy"] == "als_seed_foldin"
               for r in personalized)
    computers = client.get(url + "&section=computers", headers=headers).get_json()
    assert len(computers) == 8
    assert all(r["product_id"] in department_ids("computers") for r in computers)
    similar = client.get(f"/api/products/{seed}/similar").get_json()
    assert similar[0]["rec_strategy"] == "content_similar"


def test_weighted_session_and_dismissal():
    from datetime import datetime, timedelta, timezone
    from api.services import activity_profile
    now = datetime.now(timezone.utc)
    def event(pid, action, days=0):
        return dict(product_id=pid, action_type=action, timestamp=(now - timedelta(days=days)).isoformat())
    weights, hidden, recent = activity_profile([
        event("game", "view"), event("game", "click"), event("cart", "add_to_cart"),
        event("old", "purchase", 21), event("hidden", "dismiss"), event("hidden", "view")
    ], now)
    assert weights == {"cart": 8, "game": 4, "old": .75}
    assert hidden == {"hidden"} and recent == ["game"]


def test_feedback_and_attribution(client):
    headers = auth_headers(client)
    assert client.post("/api/interactions", json={"type": "purchase", "product_id": "P001"}, headers=headers).status_code == 400
    assert client.post("/api/interactions", json={"type": "dismiss", "product_id": "P001"}, headers=headers).status_code == 201
    assert "P001" not in {p["product_id"] for p in client.get("/api/recommendations", headers=headers).get_json()}


def test_metrics_auth(client, monkeypatch):
    monkeypatch.setenv("METRICS_TOKEN", "test-scrape")
    assert client.get("/metrics").status_code == 404
    response = client.get("/metrics", headers={"Authorization": "Bearer test-scrape"})
    assert response.status_code == 200 and b"shop_model_ready" in response.data


def test_filter_limits(client):
    assert client.get("/api/products?rating=4&price=499").get_json()[0]["product_id"] == "P001"
    assert client.get("/api/products?rating=5").get_json() == []
    assert client.get("/api/products?price=400").get_json() == []


def test_release_gate():
    import json
    from copy import deepcopy
    from ml.release import SERVING, gate
    ref = json.loads((SERVING / "reference.json").read_text())
    current = json.loads((SERVING / "evaluation.json").read_text())
    assert gate(current, current, ref, ref)["rating_drift"] == 0
    candidate = deepcopy(current)
    candidate["models"]["hybrid_als"]["ndcg@10"]["mean"] = 0
    with pytest.raises(ValueError):
        gate(candidate, current, ref, ref)
    with pytest.raises(ValueError):
        gate(current, current, dict(ref, ratings=[1, 0, 0, 0, 0]), ref)


def test_assignment_stable(client, monkeypatch):
    from api import services
    monkeypatch.setattr(services, "EXPERIMENT_ENABLED", True)
    assigned = [services.get_or_assign_experiment(str(i))["variant_key"] for i in range(30)]
    assert set(assigned) == {"hybrid", "popularity", "diverse"}
    assert services.get_or_assign_experiment("4")["variant_key"] == assigned[4]


def test_section_pages_and_recommendations(client):
    from departments import RULES, department_ids
    headers = auth_headers(client)
    for key in RULES:
        result = client.get(f"/api/products?section={key}&paginate=1&limit=4").get_json()
        assert result["total"] == len(department_ids(key)) > 4
        assert len(result["items"]) == 4
        picks = client.get(f"/api/recommendations?section={key}", headers=headers).get_json()
        assert len(picks) == 8 and all(p["product_id"] in department_ids(key) for p in picks)
    assert client.get("/api/products?section=unknown").status_code == 400
    assert client.get("/api/products?section=audio&q=unmatched_123").get_json() == []
