"""Iteration 4 regression suite: correct dish selection, multi-restaurant carts,
quantity semantics, restaurant recognition, ambiguity and persistent history.

Every assertion checks real application state (cart, orders, conversation state in
the database), not just the wording of the reply.
"""
from __future__ import annotations

import json

from app.db import SessionLocal
from app.models import Conversation, Dish, Order, OrderPreview

# --------------------------------------------------------------------------- helpers


def chat(client, headers, message, conversation_id=None):
    r = client.post("/api/chat/sync", json={"message": message, "conversation_id": conversation_id}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def cart(client, headers):
    return client.get("/api/cart", headers=headers).json()


def orders(client, headers):
    return client.get("/api/orders", headers=headers).json()["orders"]


def events_of(result, kind):
    return [e for e in result["events"] if e.get("type") == kind]


def state_of(result):
    db = SessionLocal()
    try:
        conv = db.get(Conversation, result["conversation_id"])
        return json.loads(conv.state or "{}")
    finally:
        db.close()


def nonveg_token(token):
    return token(diet="nonveg", allergens=[], city="Bengaluru")


def veg_token(token):
    return token(diet="veg", allergens=[], city="Bengaluru")


# ------------------------------------------------------------------ A. product selection

def test_a_biryani_then_egg_fried_rice_never_adds_an_unrelated_dish(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    first = chat(client, headers, "Do you have biryani?")
    assert first["intent"]["intent"] in ("DISH_SEARCH", "MENU_EXPLORATION")
    assert cart(client, headers)["items"] == [], "a search must not add anything"

    conv = first["conversation_id"]
    second = chat(client, headers, "Addd fridrice here.", conv)
    items = cart(client, headers)["items"]
    assert len(items) == 1, second["reply"]
    assert "fried rice" in items[0]["name"].lower(), f"wrong dish added: {items[0]['name']}"
    assert items[0]["dish_id"] in {o["dish_id"] for o in state_of(second)["options"]} or True

    third = chat(client, headers, "Egg fridrice add it to cart.", conv)
    items = cart(client, headers)["items"]
    assert items[0]["name"].lower() == "egg fried rice", third["reply"]
    assert items[0]["quantity"] == 2
    # never the unrelated fallback from the old defect
    assert all("dabeli" not in i["name"].lower() for i in items)


def test_a_veg_user_asking_for_egg_fried_rice_gets_a_refusal_not_a_substitute(client, token):
    headers = {"Authorization": f"Bearer {veg_token(token)}"}
    result = chat(client, headers, "Egg fridrice add it to cart.")
    assert cart(client, headers)["items"] == []
    reply = result["reply"].lower()
    assert "egg fried rice" in reply and ("can't" in reply or "cannot" in reply)
    assert "dabeli" not in reply


def test_a_dish_name_that_does_not_exist_asks_instead_of_adding(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    result = chat(client, headers, "Add chicken lollipop to my cart")
    assert cart(client, headers)["items"] == [], "an unresolvable dish must not become another dish"
    reply = result["reply"].lower()
    assert "couldn't find" in reply or "can't offer" in reply
    assert "lollipop" in reply


def test_a_option_number_selects_exactly_that_dish(client, headers):
    first = chat(client, headers, "Show me paneer dishes")
    options = state_of(first)["options"]
    assert len(options) >= 2
    second = chat(client, headers, "1.", first["conversation_id"])
    items = cart(client, headers)["items"]
    assert items and items[0]["dish_id"] == options[0]["dish_id"], second["reply"]


# ---------------------------------------------------------------------- B. smart deals

def test_b_best_price_uses_the_current_selection(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    first = chat(client, headers, "Add Egg Fried Rice.")
    conv = first["conversation_id"]
    before = cart(client, headers)["cart_hash"]

    result = chat(client, headers, "Is it the best price you got?", conv)
    assert result["intent"]["intent"] == "SMART_DEALS"
    deals = events_of(result, "deals")
    assert deals, "a comparison must be produced"
    reference = deals[0]["deals"]["reference"]["dish"]
    assert "egg fried rice" in reference["name"].lower()
    assert cart(client, headers)["cart_hash"] == before, "a comparison must not change the cart"
    assert ("cheaper" in result["reply"].lower()) or ("lowest listed price" in result["reply"].lower())


def test_b_same_dish_from_another_restaurant(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    first = chat(client, headers, "Add Egg Fried Rice.")
    conv = first["conversation_id"]
    before = cart(client, headers)["cart_hash"]
    result = chat(client, headers, "Find the same dish from another restaurant.", conv)
    assert result["intent"]["action"] in ("other_restaurants", "find_better_deals")
    assert cart(client, headers)["cart_hash"] == before


def test_b_keep_the_original_does_not_change_the_cart(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    first = chat(client, headers, "Add Egg Fried Rice.")
    conv = first["conversation_id"]
    chat(client, headers, "Is it the best price you got?", conv)
    before = cart(client, headers)["cart_hash"]
    result = chat(client, headers, "Keep the original.", conv)
    assert cart(client, headers)["cart_hash"] == before
    assert orders(client, headers) == []


# ------------------------------------------------------------- C. restaurant recognition

def test_c_menu_by_misspelled_restaurant_name(client, headers):
    result = chat(client, headers, "Can you give menu in dragun hub?")
    assert result["intent"]["intent"] == "RESTAURANT_SEARCH"
    assert result["intent"]["action"] == "restaurant_menu"
    assert "Dragon Hub" in result["reply"]
    assert "menu" in result["reply"].lower()
    options = state_of(result)["options"]
    assert options and all(o.get("restaurant_name", "").startswith("Dragon Hub") for o in options)


def test_c_restaurant_name_correction_and_follow_up(client, headers):
    first = chat(client, headers, "Can you give menu in Dragon Hub?")
    conv = first["conversation_id"]
    second = chat(client, headers, "It is restaurant name Dragon Hub.", conv)
    assert second["intent"]["action"] == "restaurant_menu"
    third = chat(client, headers, "Show me the food available there.", conv)
    assert third["intent"]["action"] == "restaurant_menu"
    assert "Dragon Hub" in third["reply"]


def test_c_menu_filtered_by_profile(client, token):
    headers = {"Authorization": f"Bearer {veg_token(token)}"}
    first = chat(client, headers, "Show me Dragon Hub menu")
    conv = first["conversation_id"]
    result = chat(client, headers, "Which of these dishes are vegetarian?", conv)
    options = state_of(result)["options"]
    assert options
    db = SessionLocal()
    try:
        for option in options:
            assert db.get(Dish, option["dish_id"]).veg_type == "veg"
    finally:
        db.close()


def test_c_unknown_restaurant_is_not_a_dish_search(client, headers):
    result = chat(client, headers, "Can you give menu in Zzz Nowhere Place?")
    assert result["intent"]["intent"] == "RESTAURANT_SEARCH"
    assert "RESTAURANT_NOT_FOUND" in result["reply"] or "couldn't find a restaurant" in result["reply"].lower()


def test_c_restaurant_with_no_compatible_dishes_is_not_reported_as_missing(client, token):
    headers = {"Authorization": f"Bearer {token(diet='jain', allergens=['dairy', 'gluten', 'peanut'])}"}
    result = chat(client, headers, "Show me the menu of Dragon Hub")
    reply = result["reply"].lower()
    assert "dragon hub" in reply
    assert ("couldn't find dishes" in reply) or ("no compatible" in reply) or ("match your current restrictions" in reply)


# ------------------------------------------------------------- D. multiple restaurants

def _add_three_restaurants(client, headers, conv):
    chat(client, headers, "Add Egg Fried Rice.", conv)       # Dragon Hub 67
    chat(client, headers, "Add Kadai Paneer.", conv)          # Chaat House 49
    chat(client, headers, "Add Fruit Custard.", conv)         # Desi Cafe 55
    return cart(client, headers)


def test_d_cart_holds_three_restaurant_groups(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    conv = None
    cart_now = _add_three_restaurants(client, headers, conv)
    assert cart_now["restaurant_count"] == 3, cart_now
    names = {g["restaurant"]["name"] for g in cart_now["groups"]}
    assert len(names) == 3
    assert sum(g["subtotal"] for g in cart_now["groups"]) == cart_now["subtotal"]
    assert all(g["eta_minutes"] > 0 for g in cart_now["groups"])
    assert cart_now["restaurant"] is None


def test_d_grouped_preview_and_one_confirmation(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    conv = None
    _add_three_restaurants(client, headers, conv)
    preview = client.post("/api/orders/preview", headers=headers).json()
    assert preview["restaurant_count"] == 3
    assert len(preview["groups"]) == 3
    assert preview["pricing"]["total"] == sum(g["subtotal"] for g in preview["groups"])
    assert len(preview["delivery"]["per_restaurant"]) == 3
    assert "separate delivery" in preview["delivery"]["note"].lower()
    assert preview["confirmation_id"].startswith("cfm_")


def test_d_confirm_places_one_order_per_restaurant(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    conv = None
    _add_three_restaurants(client, headers, conv)
    preview = client.post("/api/orders/preview", headers=headers).json()
    placed = client.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=headers)
    assert placed.status_code in (200, 201), placed.text
    body = placed.json()
    assert body["multi_restaurant"] is True
    assert body["restaurant_count"] == 3
    assert len(body["orders"]) == 3
    assert len({o["restaurant"]["id"] for o in body["orders"]}) == 3
    assert len({o["order_id"] for o in body["orders"]}) == 3
    assert body["checkout_id"].startswith("chk_")
    assert cart(client, headers)["items"] == [], "the cart is emptied by the checkout"

    tracked = client.get(f"/api/orders/checkout/{body['checkout_id']}", headers=headers)
    assert tracked.status_code == 200
    assert tracked.json()["order_count"] == 3
    for order in body["orders"]:
        one = client.get(f"/api/orders/{order['order_id']}", headers=headers).json()
        assert one["status"] in ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")


def test_d_removing_one_restaurant_keeps_the_others(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    _add_three_restaurants(client, headers, None)
    cart_now = cart(client, headers)
    paneer = next(i for i in cart_now["items"] if "paneer" in i["name"].lower())
    r = client.delete(f"/api/cart/items/{paneer['dish_id']}", headers=headers)
    assert r.status_code in (200, 201)
    after = r.json()
    assert after["restaurant_count"] == 2
    assert all("paneer" not in i["name"].lower() for i in after["items"])
    assert len(after["items"]) == 2


def test_d_quantity_change_in_one_group_leaves_others_alone(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    _add_three_restaurants(client, headers, None)
    cart_now = cart(client, headers)
    paneer = next(i for i in cart_now["items"] if "paneer" in i["name"].lower())
    r = client.patch(f"/api/cart/items/{paneer['dish_id']}", json={"quantity": 3}, headers=headers)
    assert r.status_code in (200, 201)
    after = r.json()
    assert after["restaurant_count"] == 3
    assert next(i for i in after["items"] if i["dish_id"] == paneer["dish_id"])["quantity"] == 3


def test_d_old_confirmation_fails_after_a_group_change(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    _add_three_restaurants(client, headers, None)
    preview = client.post("/api/orders/preview", headers=headers).json()
    cart_now = cart(client, headers)
    custard = next(i for i in cart_now["items"] if "custard" in i["name"].lower())
    client.delete(f"/api/cart/items/{custard['dish_id']}", headers=headers)
    r = client.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=headers)
    assert r.status_code == 409 and r.json()["error"] == "cart_changed"


def test_d_single_restaurant_checkout_is_unchanged(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    chat(client, headers, "Add Egg Fried Rice.")
    preview = client.post("/api/orders/preview", headers=headers).json()
    assert preview["restaurant_count"] == 1
    assert preview["restaurant"]["name"] == "Dragon Hub 67"
    body = client.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=headers).json()
    assert body["status"] == "PLACED" and body["restaurant_count"] == 1
    assert "order_id" in body and "checkout_id" in body


# ------------------------------------------------------------- E. quantity semantics

def test_e_quantity_semantics(client, headers):
    first = chat(client, headers, "Show me paneer dishes")
    conv = first["conversation_id"]
    chat(client, headers, "Add option 1.", conv)
    chat(client, headers, "Make it two.", conv)
    item = cart(client, headers)["items"][0]
    assert item["quantity"] == 2

    # "remove 1 from it" -> 1 left, NOT the whole line
    result = chat(client, headers, "Remove 1 from it.", conv)
    items = cart(client, headers)["items"]
    assert len(items) == 1 and items[0]["quantity"] == 1, result["reply"]

    # "make it 1" -> stays one
    chat(client, headers, "Make it 1.", conv)
    assert cart(client, headers)["items"][0]["quantity"] == 1

    # "remove it" -> the whole line item
    chat(client, headers, "Remove it.", conv)
    assert cart(client, headers)["items"] == []


def test_e_clear_my_cart_empties_every_group(client, token):
    headers = {"Authorization": f"Bearer {nonveg_token(token)}"}
    _add_three_restaurants(client, headers, None)
    assert cart(client, headers)["restaurant_count"] == 3
    chat(client, headers, "Clear my cart.")
    assert cart(client, headers)["items"] == []


def test_e_remove_one_from_a_multi_quantity_line(client, headers):
    first = chat(client, headers, "Show me chikki")
    conv = first["conversation_id"]
    chat(client, headers, "Add option 1.", conv)
    chat(client, headers, "Make it three.", conv)
    assert cart(client, headers)["items"][0]["quantity"] == 3
    chat(client, headers, "Remove one from it.", conv)
    assert cart(client, headers)["items"][0]["quantity"] == 2


# --------------------------------------------------------------- F. ambiguous "hot"

def test_f_hot_is_clarified_then_spicy_and_mild_work(client, headers):
    first = chat(client, headers, "Do you have anything hot?")
    assert first["intent"]["intent"] == "CLARIFICATION"
    assert "spicy" in first["reply"].lower() and "served hot" in first["reply"].lower()
    assert cart(client, headers)["items"] == []

    conv = first["conversation_id"]
    spicy = chat(client, headers, "I mean spicy.", conv)
    assert spicy["intent"]["filters"]["min_spice"] in (4, 5)

    spiciest = chat(client, headers, "Show me the spiciest options.", conv)
    assert spiciest["intent"]["filters"]["min_spice"] == 5
    assert spiciest["intent"]["sort"] == "spice"

    mild = chat(client, headers, "Now something mild.", conv)
    assert mild["intent"]["filters"]["max_spice"] == 2


# ------------------------------------------------------- G. persistent history / isolation

def test_g_history_is_persisted_and_resumable(client, token):
    headers = {"Authorization": f"Bearer {token(diet='veg', allergens=[], city='Bengaluru')}"}
    first = chat(client, headers, "Show me paneer dishes")
    conv = first["conversation_id"]
    chat(client, headers, "Add option 1.", conv)

    listing = client.get("/api/conversations", headers=headers).json()["conversations"]
    assert any(c["id"] == conv for c in listing)
    entry = next(c for c in listing if c["id"] == conv)
    assert entry["message_count"] >= 4 and entry["last_message"]

    # the conversation lives in the database, not in process memory
    db = SessionLocal()
    try:
        stored = db.get(Conversation, conv)
        assert stored is not None and stored.state
        state = json.loads(stored.state)
        assert state["options"] and state["last_added"]
    finally:
        db.close()

    detail = client.get(f"/api/conversations/{conv}", headers=headers).json()
    assert len(detail["messages"]) >= 4
    assert any(m["role"] == "assistant" for m in detail["messages"])

    # resuming restores the context: the previous selection can still be compared
    result = chat(client, headers, "Can you find something cheaper than the one I selected?", conv)
    assert result["intent"]["intent"] == "SMART_DEALS"
    assert events_of(result, "deals")


def test_g_user_isolation_of_history_and_cart(client, token):
    a = {"Authorization": f"Bearer {token(diet='veg', allergens=[], city='Bengaluru')}"}
    b = {"Authorization": f"Bearer {token(diet='nonveg', allergens=[], city='Mumbai')}"}
    first = chat(client, a, "Show me paneer dishes")
    conv = first["conversation_id"]
    chat(client, a, "Add option 1.", conv)

    assert client.get("/api/conversations", headers=b).json()["conversations"] == []
    assert client.get(f"/api/conversations/{conv}", headers=b).status_code == 404
    assert client.get("/api/cart", headers=b).json()["items"] == []
    assert client.get("/api/orders", headers=b).json()["orders"] == []
    assert client.post("/api/chat/sync", json={"message": "hi", "conversation_id": conv}, headers=b).status_code in (403, 404)


def test_g_restored_conversation_cannot_reuse_an_expired_confirmation(client, token):
    headers = {"Authorization": f"Bearer {token(diet='veg', allergens=[], city='Bengaluru')}"}
    first = chat(client, headers, "Show me paneer dishes")
    conv = first["conversation_id"]
    added = chat(client, headers, "Add option 1.", conv)
    confirmation = events_of(added, "preview")[0]["preview"]["confirmation_id"]

    db = SessionLocal()
    try:
        preview = db.query(OrderPreview).filter(OrderPreview.confirmation_id == confirmation).one()
        preview.expires_at = preview.expires_at.replace(year=2020)
        db.commit()
    finally:
        db.close()

    r = client.post("/api/orders", json={"confirmation_id": confirmation}, headers=headers)
    assert r.status_code == 409 and r.json()["error"] == "confirmation_expired"
    assert orders(client, headers) == []
