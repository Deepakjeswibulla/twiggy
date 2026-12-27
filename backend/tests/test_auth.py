"""Authentication and user isolation tests."""
from __future__ import annotations

import uuid


def _email() -> str:
    return f"user-{uuid.uuid4().hex[:10]}@example.com"


def test_signup_and_login(client):
    email = _email()
    r = client.post("/api/auth/signup", json={
        "email": email, "password": "correct-horse-battery", "name": "Asha",
        "diet": "eggetarian", "allergens": ["peanuts"], "city": "Mumbai", "budget": 400,
    })
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["token"]
    assert body["user"]["diet"] == "eggetarian"
    assert body["user"]["allergens"] == ["peanut"]  # normalised synonym
    assert body["user"]["city"] == "Mumbai"

    login = client.post("/api/auth/login", json={"email": email, "password": "correct-horse-battery"})
    assert login.status_code == 200
    assert login.json()["token"]

    me = client.get("/api/me", headers={"Authorization": f"Bearer {login.json()['token']}"})
    assert me.status_code == 200 and me.json()["email"] == email


def test_signup_duplicate_email_rejected(client):
    email = _email()
    body = {"email": email, "password": "another-long-password"}
    assert client.post("/api/auth/signup", json=body).status_code == 201
    assert client.post("/api/auth/signup", json=body).status_code == 409


def test_login_wrong_password(client):
    email = _email()
    client.post("/api/auth/signup", json={"email": email, "password": "another-long-password"})
    r = client.post("/api/auth/login", json={"email": email, "password": "wrong-password-123"})
    assert r.status_code == 401


def test_invalid_tokens_rejected(client):
    assert client.get("/api/me").status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/api/me", headers={"Authorization": "Basic abc"}).status_code == 401


def test_eval_token_works_without_signup(client):
    r = client.post("/api/eval/token", json={"diet": "eggetarian", "allergens": ["peanut"], "city": "Chennai", "budget": 500})
    assert r.status_code == 200
    token = r.json()["token"]
    me = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["diet"] == "eggetarian"
    assert me.json()["city"] == "Chennai"
    assert me.json()["address"]  # default address in the selected city


def test_eval_token_supports_all_diets_and_validates_input(client):
    for diet in ("veg", "jain", "eggetarian", "nonveg"):
        assert client.post("/api/eval/token", json={"diet": diet, "allergens": [], "city": "Pune"}).status_code == 200
    assert client.post("/api/eval/token", json={"diet": "carnivore", "allergens": [], "city": "Pune"}).status_code == 422
    assert client.post("/api/eval/token", json={"diet": "veg", "allergens": [], "city": "Atlantis"}).status_code == 422


def test_user_isolation(client, token):
    a = {"Authorization": f"Bearer {token()}"}
    b = {"Authorization": f"Bearer {token()}"}
    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=a)
    assert client.get("/api/cart", headers=b).json()["items"] == []
    assert client.delete("/api/cart/items/D0001", headers=b).status_code == 409
    assert len(client.get("/api/cart", headers=a).json()["items"]) == 1


def test_user_cannot_read_other_users_order(client, token):
    a = {"Authorization": f"Bearer {token()}"}
    b = {"Authorization": f"Bearer {token()}"}
    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=a)
    cid = client.post("/api/orders/preview", headers=a).json()["confirmation_id"]
    order = client.post("/api/orders", json={"confirmation_id": cid}, headers=a).json()
    assert client.get(f"/api/orders/{order['order_id']}", headers=b).status_code == 409
    assert client.get("/api/orders", headers=b).json()["count"] == 0


def test_profile_update(client, token):
    h = {"Authorization": f"Bearer {token()}"}
    r = client.patch("/api/me", json={"diet": "jain", "allergens": ["groundnuts"], "budget": 300}, headers=h)
    assert r.status_code == 200
    assert r.json()["diet"] == "jain"
    assert r.json()["allergens"] == ["peanut"]
    assert r.json()["budget"] == 300
