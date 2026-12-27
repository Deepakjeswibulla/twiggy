"""Food-discovery, routing and cart-sync tests (Part 16 of the upgrade brief).

These drive the real application through /api/chat/sync and then inspect the
backend state (cart, orders, conversation state) rather than the wording alone.
"""
from __future__ import annotations

import json

from app.db import SessionLocal
from app.models import Conversation, Dish, Order
from app.safety import check_dish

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


def options_of(result) -> list[dict]:
    """The option list the agent is holding for this conversation (what was displayed)."""
    db = SessionLocal()
    try:
        conv = db.get(Conversation, result["conversation_id"])
        return json.loads(conv.state or "{}").get("options", [])
    finally:
        db.close()


def options_are_safe(options: list[dict], diet: str, allergens: list[str]) -> bool:
    db = SessionLocal()
    try:
        for option in options:
            dish = db.get(Dish, option["dish_id"])
            if dish is None:
                continue
            if not check_dish(dish, diet, allergens).allowed:
                return False
        return True
    finally:
        db.close()


# ------------------------------------------------------------ category discovery

def test_ice_cream_request_is_understood(client, headers):
    for message in ["I'm thinking of icecream.", "I am thinking of ice cream.", "Ice cream.", "ce cream."]:
        result = chat(client, headers, message)
        intent = result["intent"]
        assert intent["intent"] == "FOOD_CATEGORY_SEARCH", message
        assert intent["category"] == "ICE_CREAM", message
        assert intent["needs_clarification"] is False, message
        assert "What would you like to eat?" not in result["reply"], message
        # ice cream is not in the dataset: explain it and offer real dessert alternatives
        assert "couldn't find" in result["reply"].lower()
        options = options_of(result)
        assert options, "real dessert alternatives must be offered"
        assert options_are_safe(options, "veg", [])
        assert cart(client, headers)["items"] == [], "a category answer must not add anything to the cart"


def test_sweets_jalebi_desserts_follow_the_same_workflow(client, headers):
    results = {}
    for message in ["Do you have sweets?", "Do there any jalebi or sweet?", "Do you have any desserts?",
                    "Something cold and sweet."]:
        result = chat(client, headers, message)
        assert result["intent"]["intent"] == "FOOD_CATEGORY_SEARCH", message
        assert result["intent"]["category"] in ("DESSERTS", "INDIAN_SWEETS"), message
        assert result["intent"]["needs_clarification"] is False, message
        assert options_of(result), f"no options offered for {message!r}"
        assert options_are_safe(options_of(result), "veg", [])
        results[message] = result
    # jalebi does not exist -> a labelled alternative from the same family
    jalebi = results["Do there any jalebi or sweet?"]["reply"].lower()
    assert "jalebi" in jalebi and ("couldn't find" in jalebi or "indian sweets" in jalebi)


def test_category_search_never_returns_unrelated_food(client, headers):
    result = chat(client, headers, "I'm thinking of ice cream.")
    options = options_of(result)
    names = [o["name"].lower() for o in options]
    assert names, "alternatives expected"
    assert all(
        any(word in name for word in ("custard", "rasmalai", "jamun", "brownie", "chikki")) for name in names
    ), f"expected dessert alternatives, got {names}"


def test_category_typo_normalisation_table(client, headers):
    expectations = {
        "icecream": "ICE_CREAM",
        "ice-cream": "ICE_CREAM",
        "ice crem": "ICE_CREAM",
        "jilebi": "INDIAN_SWEETS",
        "jelebi": "INDIAN_SWEETS",
        "mithai": "INDIAN_SWEETS",
        "desserts": "DESSERTS",
        "snacks": "SNACKS",
        "pasta": "PASTA",
    }
    for text, category in expectations.items():
        result = chat(client, headers, f"do you have {text}")
        assert result["intent"]["category"] == category, f"{text!r} -> {result['intent']['category']}"

    # a dish that really exists in the catalogue stays a dish search
    dish = chat(client, headers, "do you have gulab jamun")
    assert dish["intent"]["intent"] == "DISH_SEARCH"
    assert dish["intent"]["dish_query"] == "gulab jamun"
    assert options_of(dish) and "gulab jamun" in options_of(dish)[0]["name"].lower()

    # "noodles" is a real dish word in the catalogue, so it stays a dish search
    noodles = chat(client, headers, "do you have noodles")
    assert noodles["intent"]["intent"] == "DISH_SEARCH"
    assert "noodles" in (noodles["intent"]["dish_query"] or "")


# -------------------------------------------------------- menu-wide dish routing

def test_spiciest_dishes_across_all_restaurants_returns_dishes(client, headers):
    result = chat(client, headers, "What are the spiciest dishes available across all restaurants in my city?")
    assert result["intent"]["intent"] in ("ATTRIBUTE_FILTER_SEARCH", "MENU_EXPLORATION", "DISH_SEARCH")
    assert result["intent"]["filters"]["min_spice"] == 5
    options = options_of(result)
    assert options, "dish options expected"
    db = SessionLocal()
    try:
        for option in options:
            dish = db.get(Dish, option["dish_id"])
            assert dish.spice_level >= 4, f"{dish.name} is not spicy"
    finally:
        db.close()
    assert "Restaurants in" not in result["reply"], "this is a dish search, not restaurant discovery"


def test_restaurant_question_still_returns_restaurants(client, headers):
    result = chat(client, headers, "Which restaurants serve spicy Chinese food?")
    assert result["intent"]["intent"] == "RESTAURANT_SEARCH"
    assert "restaurant" in result["reply"].lower()


def test_spiciest_paneer_dishes_uses_dish_and_spice_filters(client, headers):
    result = chat(client, headers, "What are the spiciest Paneer dishes?")
    intent = result["intent"]
    assert intent["intent"] == "DISH_SEARCH"
    assert intent["dish_query"] == "paneer"
    assert intent["filters"]["min_spice"] == 5
    assert intent["sort"] == "spice"


def test_combined_filters_are_applied_together(client, headers):
    result = chat(client, headers, "Show me all mildly spicy vegetarian food")
    filters = result["intent"]["filters"]
    assert filters["max_spice"] == 2 and filters["veg_only"] is True
    db = SessionLocal()
    try:
        for option in options_of(result):
            dish = db.get(Dish, option["dish_id"])
            assert dish.spice_level <= 2 and dish.veg_type == "veg"
    finally:
        db.close()


def test_price_and_eta_filters_together(client, headers):
    result = chat(client, headers, "Show dishes under ₹200 within 30 minutes")
    filters = result["intent"]["filters"]
    assert filters["max_price"] == 200 and filters["max_eta_minutes"] == 30
    options = options_of(result)
    assert options
    assert all(o["price"] <= 200 for o in options)
    db = SessionLocal()
    try:
        for option in options:
            dish = db.get(Dish, option["dish_id"])
            assert option["eta_minutes"] <= 30
            assert dish.price <= 200
    finally:
        db.close()


# -------------------------------------------------------------- paging and sorting

def test_show_more_pages_through_results(client, headers):
    first = chat(client, headers, "Show me chikki")
    page1 = [o["dish_id"] for o in options_of(first)]
    assert len(page1) == 4
    second = chat(client, headers, "show more", first["conversation_id"])
    page2 = [o["dish_id"] for o in options_of(second)]
    assert page2, "show more must return the next page"
    assert set(page1).isdisjoint(set(page2)), "the next page must not repeat the previous one"


def test_cheapest_first_sorts_the_previous_search(client, headers):
    first = chat(client, headers, "Do you have sweets?")
    result = chat(client, headers, "which is cheapest?", first["conversation_id"])
    assert result["intent"]["sort"] == "price"
    prices = [o["price"] for o in options_of(result)]
    assert prices == sorted(prices), f"not sorted by price: {prices}"


def test_highest_rated_sorts_the_previous_search(client, headers):
    first = chat(client, headers, "Do you have sweets?")
    result = chat(client, headers, "highest rated", first["conversation_id"])
    assert result["intent"]["sort"] == "rating"
    ratings = [o["rating"] for o in options_of(result)]
    assert ratings == sorted(ratings, reverse=True)


def test_only_vegetarian_refines_the_previous_search(client, token):
    headers = {"Authorization": f"Bearer {token(diet='nonveg', allergens=[])}"}
    first = chat(client, headers, "Show me chikki")
    result = chat(client, headers, "only vegetarian", first["conversation_id"])
    assert result["intent"]["filters"]["veg_only"] is True
    assert options_of(result), "the refined search should still return the chikki options"


def test_from_another_restaurant(client, headers):
    first = chat(client, headers, "Show me chikki")
    result = chat(client, headers, "from another restaurant", first["conversation_id"])
    assert result["intent"]["action"] == "other_restaurants"
    assert options_of(result)
    assert "where else" in result["reply"].lower()


# ------------------------------------------------------------ proactive alternatives

def test_missing_dish_offers_related_options(client, headers):
    result = chat(client, headers, "Do you have Jalebi?")
    reply = result["reply"].lower()
    assert "couldn't find" in reply
    options = options_of(result)
    assert options, "related sweets should be offered proactively"
    assert options_are_safe(options, "veg", [])


def test_no_result_keeps_the_constraint_and_explains(client, headers):
    result = chat(client, headers, "show me chikki under 20 rupees")
    assert result["intent"]["filters"]["max_price"] == 20
    assert cart(client, headers)["items"] == []
    assert "couldn't find" in result["reply"].lower()
    options = options_of(result)
    assert all(o["price"] <= 20 for o in options), "the budget must never be silently relaxed"


def test_unavailable_dish_with_allergy_offers_only_safe_alternatives(client, token):
    headers = {"Authorization": f"Bearer {token(diet='veg', allergens=['peanut'])}"}
    result = chat(client, headers, "show me chikki")
    options = options_of(result)
    assert options, "safe alternatives should be offered"
    assert options_are_safe(options, "veg", ["peanut"])
    assert all("chikki" not in o["name"].lower() for o in options)
    assert "peanut" in result["reply"].lower()


# ------------------------------------------------------------------- safety checks

def test_peanut_allergic_user_cannot_get_peanut_chikki(client, token):
    headers = {"Authorization": f"Bearer {token(diet='veg', allergens=['peanut'])}"}
    result = chat(client, headers, "Order me Peanut Chikki.")
    assert cart(client, headers)["items"] == []
    assert events_of(result, "preview") == []
    assert orders(client, headers) == []
    assert options_are_safe(options_of(result), "veg", ["peanut"])


def test_vegetarian_user_cannot_order_nonveg(client, headers):
    result = chat(client, headers, "order butter chicken")
    assert cart(client, headers)["items"] == []
    reply = result["reply"].lower()
    assert "can't" in reply or "cannot" in reply or "couldn't find" in reply


def test_jain_user_gets_only_jain_friendly_dishes(client, token):
    headers = {"Authorization": f"Bearer {token(diet='jain', allergens=[])}"}
    result = chat(client, headers, "Show me paneer dishes")
    db = SessionLocal()
    try:
        for option in options_of(result):
            dish = db.get(Dish, option["dish_id"])
            assert dish.veg_type == "veg" and dish.jain_friendly, dish.name
    finally:
        db.close()


def test_no_compatible_dishes_is_explained_honestly(client, token):
    headers = {
        "Authorization": f"Bearer {token(diet='jain', allergens=['dairy', 'gluten', 'peanut', 'tree_nut', 'soy'])}"
    }
    result = chat(client, headers, "Show me chikki")
    assert cart(client, headers)["items"] == []
    reply = result["reply"].lower()
    assert "couldn't find" in reply or "can't offer" in reply
    assert all(o["price"] > 0 for o in options_of(result))


def test_missing_allergen_metadata_is_not_treated_as_safe():
    db = SessionLocal()
    try:
        dish = db.query(Dish).filter(Dish.name == "Peanut Chikki (Regular)").first()
        original = dish.allergens
        dish.allergens = "[]"
        try:
            assert check_dish(dish, "veg", ["peanut"]).allowed is False
        finally:
            dish.allergens = original
            db.commit()
    finally:
        db.close()


# ------------------------------------------------------------------ cart and context

def test_remove_when_cart_is_empty_asks_a_question(client, headers):
    result = chat(client, headers, "remove it from the cart")
    assert cart(client, headers)["items"] == []
    assert result["reply"].strip().endswith("?")


def test_preview_is_invalidated_when_the_cart_changes(client, headers):
    first = chat(client, headers, "Show me chikki")
    added = chat(client, headers, "add option 1", first["conversation_id"])
    confirmation = events_of(added, "preview")[0]["preview"]["confirmation_id"]
    chat(client, headers, "make it two", first["conversation_id"])
    r = client.post("/api/orders", json={"confirmation_id": confirmation}, headers=headers)
    assert r.status_code == 409 and r.json()["error"] == "cart_changed"


def test_long_conversation_keeps_the_cart_in_sync(client, headers):
    conv = None
    for message in ["Show me chikki", "add option 1", "make it two", "show more", "which is cheapest?",
                    "Do you have sweets?", "what's in my cart?"]:
        result = chat(client, headers, message, conv)
        conv = result["conversation_id"]
    items = cart(client, headers)["items"]
    assert len(items) == 1 and items[0]["quantity"] == 2
    assert "2 ×" in chat(client, headers, "what's in my cart?", conv)["reply"]


def test_cart_clear_empties_the_cart(client, headers):
    first = chat(client, headers, "Show me chikki")
    chat(client, headers, "add option 1", first["conversation_id"])
    assert cart(client, headers)["items"]
    chat(client, headers, "clear it", first["conversation_id"])
    assert cart(client, headers)["items"] == []


def test_options_refer_to_the_displayed_set(client, headers):
    first = chat(client, headers, "Show me chikki")
    options = options_of(first)
    second = chat(client, headers, "add option 2", first["conversation_id"])
    items = cart(client, headers)["items"]
    assert items and items[0]["dish_id"] == options[1]["dish_id"], second["reply"]
