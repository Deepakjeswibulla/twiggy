"""Commerce API tests: search, menus, ETA, cart, order lifecycle."""
from __future__ import annotations

from app.db import SessionLocal
from app.geo import haversine_km
from app.models import Dish, Restaurant


def _open_veg_dish() -> Dish:
    db = SessionLocal()
    try:
        for dish in db.query(Dish).all():
            restaurant = db.get(Restaurant, dish.restaurant_id)
            if restaurant.is_open and dish.veg_type == "veg":
                return dish
        raise AssertionError("no open veg dish in dataset")
    finally:
        db.close()


def test_menu_for_r001_returns_25_dishes(client, headers):
    r = client.get("/api/restaurants/R001/menu", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "R001"
    assert len(body["dishes"]) == 25
    dish = body["dishes"][0]
    for field in ("dish_id", "name", "veg_type", "jain_friendly", "spice_level", "allergens", "price", "prep_minutes", "rating"):
        assert field in dish


def test_search_returns_only_compatible_dishes(client, token):
    h = {"Authorization": f"Bearer {token(diet='veg', allergens=['peanut'], city='Bengaluru')}"}
    body = client.get("/api/restaurants?limit=20", headers=h).json()
    assert body["count"] > 0
    for restaurant in body["restaurants"]:
        for dish in restaurant["matching_dishes"]:
            assert dish["veg_type"] == "veg"
            assert "peanut" not in dish["allergens"]
            assert dish["compatible"] is True


def test_cuisine_filter(client, headers):
    body = client.get("/api/restaurants?cuisine=Chinese&limit=20", headers=headers).json()
    assert body["count"] > 0
    assert all("Chinese" in r["cuisine"] for r in body["restaurants"])


def test_price_filter(client, headers):
    body = client.get("/api/restaurants?max_price=120&limit=20", headers=headers).json()
    assert body["count"] > 0
    for restaurant in body["restaurants"]:
        assert all(d["price"] <= 120 for d in restaurant["matching_dishes"])


def test_rating_filter(client, headers):
    body = client.get("/api/restaurants?min_rating=4.5&limit=20", headers=headers).json()
    assert all(r["rating"] >= 4.5 for r in body["restaurants"])


def test_query_filter_matches_dish_names(client, headers):
    body = client.get("/api/restaurants?query=biryani&limit=25", headers=headers).json()
    assert body["count"] > 0
    names = [d["name"].lower() for r in body["restaurants"] for d in r["matching_dishes"]]
    cuisines = [r["cuisine"] for r in body["restaurants"]]
    names_of_restaurants = [r["name"].lower() for r in body["restaurants"]]
    assert (
        any("biryani" in n for n in names)
        or "Biryani" in cuisines
        or any("biryani" in n for n in names_of_restaurants)
    )


def test_eta_is_prep_plus_travel(client, headers):
    body = client.get("/api/restaurants/R001/menu", headers=headers).json()
    dish = body["dishes"][0]
    distance = body["distance_km"]
    travel = max(1, -(-int(distance * 1000) // 1000))  # sanity: positive
    assert travel > 0
    assert dish["eta_minutes"] == dish["prep_minutes"] + body["travel_minutes"]
    assert body["travel_minutes"] >= 1


def test_haversine_distance_is_reasonable(client, headers):
    body = client.get("/api/restaurants/R001/menu", headers=headers).json()
    db = SessionLocal()
    try:
        r = db.get(Restaurant, "R001")
        me = client.get("/api/me", headers=headers).json()
        expected = haversine_km(me["lat"], me["lng"], r.lat, r.lng)
        assert abs(body["distance_km"] - round(expected, 2)) < 0.01
    finally:
        db.close()


def test_closed_restaurant_cannot_be_ordered_from(client, headers):
    db = SessionLocal()
    try:
        closed = db.query(Restaurant).filter(Restaurant.is_open.is_(False)).first()
        dish = next(d for d in closed.dishes if d.veg_type == "veg")
        city = closed.city
    finally:
        db.close()
    h = {"Authorization": f"Bearer {token_veg(city)}"}
    r = client.post("/api/cart/items", json={"dish_id": dish.id, "quantity": 1}, headers=h)
    assert r.status_code == 409
    assert r.json()["error"] == "restaurant_closed"


def token_veg(city: str) -> str:
    from app.deps import create_user
    from app.db import SessionLocal as S

    db = S()
    try:
        _, tok = create_user(db, diet="veg", allergens=[], city=city, is_eval_user=True)
        return tok
    finally:
        db.close()


def test_closed_restaurant_hidden_from_search(client, headers):
    body = client.get("/api/restaurants?limit=50", headers=headers).json()
    assert all(r["is_open"] for r in body["restaurants"])


def test_cart_operations_and_totals(client, headers):
    dish = _open_veg_dish()
    r = client.post("/api/cart/items", json={"dish_id": dish.id, "quantity": 1}, headers=headers)
    assert r.status_code == 200
    assert r.json()["subtotal"] == dish.price
    r = client.post("/api/cart/items", json={"dish_id": dish.id, "quantity": 1}, headers=headers)
    assert r.json()["items"][0]["quantity"] == 2
    assert r.json()["subtotal"] == dish.price * 2
    r = client.patch(f"/api/cart/items/{dish.id}", json={"quantity": 3}, headers=headers)
    assert r.json()["items"][0]["quantity"] == 3
    r = client.delete(f"/api/cart/items/{dish.id}", headers=headers)
    assert r.json()["items"] == []
    assert r.json()["total"] == 0


def test_cart_supports_multiple_restaurants(client, headers):
    """Iteration 4: a cart may hold dishes from several restaurants, grouped per restaurant."""
    db = SessionLocal()
    try:
        dishes = [d for d in db.query(Dish).all()
                  if d.veg_type == "veg" and db.get(Restaurant, d.restaurant_id).is_open]
        first = dishes[0]
        other = next(d for d in dishes if d.restaurant_id != first.restaurant_id)
    finally:
        db.close()
    assert client.post("/api/cart/items", json={"dish_id": first.id, "quantity": 1}, headers=headers).status_code == 200
    r = client.post("/api/cart/items", json={"dish_id": other.id, "quantity": 1}, headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["restaurant_count"] == 2
    assert {g["restaurant"]["id"] for g in body["groups"]} == {first.restaurant_id, other.restaurant_id}
    assert sum(g["subtotal"] for g in body["groups"]) == body["subtotal"]
    assert body["restaurant"] is None, "a multi-restaurant cart has no single restaurant"
    # each group carries its own ETA
    assert all(g["eta_minutes"] >= 1 for g in body["groups"])


def test_invalid_dish_and_quantity_rejected(client, headers):
    assert client.post("/api/cart/items", json={"dish_id": "D9999", "quantity": 1}, headers=headers).status_code == 409
    assert client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 0}, headers=headers).status_code == 409
    assert client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 999}, headers=headers).status_code == 409


def test_preview_and_place_order(client, headers):
    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=headers)
    preview = client.post("/api/orders/preview", headers=headers).json()
    assert preview["confirmation_id"].startswith("cfm_")
    assert preview["pricing"]["total"] == preview["pricing"]["subtotal"]
    assert preview["delivery"]["eta_minutes"] >= 1
    assert preview["expires_at"]
    order = client.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=headers)
    assert order.status_code == 201
    body = order.json()
    assert body["status"] == "PLACED"
    assert body["total"] == preview["pricing"]["total"]
    # the cart is empty after a successful order
    assert client.get("/api/cart", headers=headers).json()["items"] == []


def test_order_lifecycle_and_cancel(client, headers):
    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=headers)
    cid = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    order = client.post("/api/orders", json={"confirmation_id": cid}, headers=headers).json()
    tracked = client.get(f"/api/orders/{order['order_id']}", headers=headers).json()
    assert tracked["status"] in ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
    assert tracked["timeline"][0]["status"] == "PLACED"
    cancelled = client.post(f"/api/orders/{order['order_id']}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"


def test_cannot_cancel_delivered_order(client, headers):
    from datetime import datetime, timedelta, timezone

    from app.db import SessionLocal as S
    from app.models import Order

    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=headers)
    cid = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    order = client.post("/api/orders", json={"confirmation_id": cid}, headers=headers).json()
    db = S()
    row = db.get(Order, order["order_id"])
    row.status = "DELIVERED"
    row.next_transition_at = None
    db.commit()
    db.close()
    r = client.post(f"/api/orders/{order['order_id']}/cancel", headers=headers)
    assert r.status_code == 409 and r.json()["error"] == "cannot_cancel"


def test_simulator_advances_orders(client, headers):
    from datetime import datetime, timedelta, timezone

    from app.db import SessionLocal as S
    from app.models import Order
    from app.services.orders import advance_due_orders

    client.post("/api/cart/items", json={"dish_id": "D0001", "quantity": 1}, headers=headers)
    cid = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    order = client.post("/api/orders", json={"confirmation_id": cid}, headers=headers).json()
    db = S()
    row = db.get(Order, order["order_id"])
    row.next_transition_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    advance_due_orders(db)
    db.refresh(row)
    assert row.status == "ACCEPTED"
    assert row.accepted_at is not None
    db.close()


def test_empty_cart_cannot_be_previewed(client, headers):
    r = client.post("/api/orders/preview", headers=headers)
    assert r.status_code == 409 and r.json()["error"] == "empty_cart"
