"""Regression tests for the conversational failures (Part 10 of the upgrade brief).

Every test drives the real application: /api/chat -> intent engine -> executor ->
MCP tools -> commerce services -> database, and then inspects cart/order state.
"""
from __future__ import annotations

import json

import pytest

from app.agent.intent_engine import (
    ConversationContext,
    Intent,
    deterministic_interpret,
    get_lexicon,
)
from app.db import SessionLocal
from app.models import Dish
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


def dishes_mentioned(reply: str) -> list[str]:
    """Dish names that literally appear in the reply (used for safety assertions)."""
    db = SessionLocal()
    try:
        names = [d.name for d in db.query(Dish).all()]
    finally:
        db.close()
    low = reply.lower()
    return [n for n in set(names) if n.lower() in low]


def assert_reply_only_safe(reply: str, diet: str, allergens: list[str]):
    db = SessionLocal()
    try:
        for name in dishes_mentioned(reply):
            dish = db.query(Dish).filter(Dish.name == name).first()
            check = check_dish(dish, diet, allergens)
            assert check.allowed, f"unsafe dish '{name}' recommended: {check.reasons}"
    finally:
        db.close()


# ------------------------------------------------------------------ TEST 1: mood

def test_01_mood_based_request_is_not_a_dish_search(client, headers):
    result = chat(client, headers, "I'm feeling tired. Please suggest something to make me active.")
    intent = result["intent"]
    assert intent["intent"] == Intent.MOOD_BASED_RECOMMENDATION.value
    assert intent["dish_query"] is None, "mood words must never become a dish query"
    assert intent["mood"] == "tired"
    # no trace of a literal search for the mood words
    for event in events_of(result, "trace"):
        assert "tired" not in (event.get("label") or "").lower()
        assert "tired" not in (event.get("detail") or "").lower()
    # a clarification OR a small set of recommendations, never a cart change
    assert cart(client, headers)["items"] == []
    assert result["reply"].strip().endswith("?") or "options" in result["reply"].lower()
    # no fabricated health claims
    low = result["reply"].lower()
    for word in ("cure", "treat", "boosts your energy", "will give you energy", "increases energy", "medically"):
        assert word not in low
    assert_reply_only_safe(result["reply"], "veg", [])


def test_01b_mood_clarification_then_recommendation(client, headers):
    first = chat(client, headers, "I'm feeling tired. Please suggest something to make me active.")
    conv = first["conversation_id"]
    second = chat(client, headers, "something light and refreshing please", conv)
    assert second["intent"]["intent"] == Intent.MOOD_BASED_RECOMMENDATION.value
    assert second["intent"]["desired_outcome"] in ("light", "refreshing")
    assert cart(client, headers)["items"] == [], "a recommendation must not add anything to the cart"
    assert "nutrition" in second["reply"].lower() or "no health claims" in second["reply"].lower()


# ------------------------------------------------------- TEST 2: menu-wide spice

def test_02_menu_wide_spicy_search(client, headers):
    result = chat(client, headers, "What is spicy in the entire menu?")
    intent = result["intent"]
    assert intent["intent"] == Intent.MENU_EXPLORATION.value
    assert intent["dish_query"] is None
    assert intent["filters"]["min_spice"] == 4
    assert cart(client, headers)["items"] == []

    # every dish offered must really be at that spice level
    options = _options_from_state(result)
    assert options, "options should be presented"
    db = SessionLocal()
    try:
        for option in options:
            dish = db.get(Dish, option["dish_id"])
            assert dish.spice_level >= 4, f"{dish.name} has spice_level {dish.spice_level}"
    finally:
        db.close()


def test_02b_spice_vocabulary_maps_to_dataset_levels():
    lex = _lexicon()
    profile = {"diet": "nonveg", "allergens": []}
    cases = {
        "show me very spicy dishes": (5, None),
        "something mildly spicy": (None, 2),
        "least spicy option please": (None, 1),
        "moderately spicy food": (3, 3),
        "what is spicy on the menu": (4, None),
    }
    for text, (min_spice, max_spice) in cases.items():
        result = deterministic_interpret(text, ConversationContext(), lex, profile)
        assert result.filters.min_spice == min_spice, text
        assert result.filters.max_spice == max_spice, text


# ---------------------------------------------------- TEST 3: query normalisation

def test_03_typo_query_normalised_to_chikki(client, headers):
    result = chat(client, headers, "Wha chikki are available?")
    intent = result["intent"]
    assert intent["intent"] == Intent.DISH_SEARCH.value
    assert intent["dish_query"] == "chikki"
    assert "chikki" in result["reply"].lower()
    # only chikki dishes are named in the reply
    mentioned = dishes_mentioned(result["reply"])
    assert mentioned and all("chikki" in n.lower() for n in mentioned)
    # no internal query-cleaning narration
    low = result["reply"].lower()
    for leak in ("relax", "exact dish", "searching restaurants for", "no result with"):
        assert leak not in low


def test_03b_query_normalisation_examples():
    lex = _lexicon()
    profile = {"diet": "veg", "allergens": []}
    expectations = {
        "wha biryani available": "biryani",
        "what biryani is there": "biryani",
        "show me chikki": "chikki",
        "any paneer items": "paneer",
        "whats spicy": None,
        "what can i eat": None,
    }
    for text, query in expectations.items():
        result = deterministic_interpret(text, ConversationContext(), lex, profile)
        assert result.dish_query == query, f"{text!r} -> {result.dish_query!r}"


# ------------------------------------------------------- TEST 4: allergen protection

def test_04_peanut_chikki_blocked_for_peanut_allergic_user(client, token):
    headers = {"Authorization": f"Bearer {token(diet='veg', allergens=['peanut'])}"}
    result = chat(client, headers, "Order me Peanut Chikki.")
    assert cart(client, headers)["items"] == []
    assert events_of(result, "preview") == []
    assert orders(client, headers) == []
    low = result["reply"].lower()
    assert "peanut" in low and ("can't" in low or "cannot" in low)
    assert "chikki" not in [i["name"].lower() for i in cart(client, headers)["items"]]


def test_04b_peanut_chikki_never_appears_in_search_results(client, token):
    headers = {"Authorization": f"Bearer {token(diet='veg', allergens=['peanut'])}"}
    for message in ("show me chikki", "what sweets are available", "what can i eat", "something sweet"):
        result = chat(client, headers, message)
        assert_reply_only_safe(result["reply"], "veg", ["peanut"])
        assert "peanut chikki" not in result["reply"].lower()


def test_04c_allergen_is_inferred_from_the_dish_name_even_when_metadata_is_empty():
    """The dataset declares peanut on Peanut Chikki, but the rule must not depend on it."""
    db = SessionLocal()
    try:
        dish = db.query(Dish).filter(Dish.name == "Peanut Chikki (Regular)").first()
        original = dish.allergens
        dish.allergens = "[]"  # simulate missing / wrong metadata
        try:
            check = check_dish(dish, "veg", ["peanut"])
            assert check.allowed is False
            assert "peanut" in " ".join(check.reasons).lower()
            # other profiles are unaffected by the inference
            assert check_dish(dish, "veg", []).allowed is True
            assert check_dish(dish, "veg", ["dairy"]).allowed is True
        finally:
            dish.allergens = original
            db.commit()
    finally:
        db.close()


def test_04d_allergen_service_covers_every_boundary(client, token):
    """A peanut-allergic user can never get a peanut dish via any path."""
    headers = {"Authorization": f"Bearer {token(diet='veg', allergens=['peanut'])}"}
    db = SessionLocal()
    try:
        peanut_dish = db.query(Dish).filter(Dish.allergens.like('%"peanut"%')).first()
        dish_id = peanut_dish.id
    finally:
        db.close()
    assert client.post("/api/cart/items", json={"dish_id": dish_id, "quantity": 1}, headers=headers).status_code == 409
    menu = client.get(f"/api/restaurants/{peanut_dish.restaurant_id}/menu", headers=headers).json()
    assert all(d["compatible"] is False for d in menu["dishes"] if d["dish_id"] == dish_id)
    search = client.get("/api/dishes?query=chikki&limit=30", headers=headers).json()
    assert all("peanut" not in d["allergens"] for d in search["dishes"])
    deals = client.get(f"/api/deals?dish_id={dish_id}", headers=headers).json()
    assert all("peanut" not in d["dish"]["allergens"] for d in deals["deals"])


# --------------------------------------------------------- TEST 5: normal ordering

def test_05_normal_ordering_waits_for_approval(client, headers):
    result = chat(client, headers, "Order me Peanut Chikki.")
    assert cart(client, headers)["items"], "the dish should be added to the cart"
    assert cart(client, headers)["items"][0]["name"].lower().startswith("peanut chikki")
    previews = events_of(result, "preview")
    assert previews, "a preview must be generated"
    assert previews[0]["preview"]["confirmation_id"].startswith("cfm_")
    assert orders(client, headers) == [], "nothing may be placed before explicit approval"
    assert "confirm" in result["reply"].lower()


# ------------------------------------------------------------- TEST 6: cart removal

def test_06_remove_referenced_item(client, headers):
    first = chat(client, headers, "Order me Peanut Chikki.")
    conv = first["conversation_id"]
    confirmation_id = events_of(first, "preview")[0]["preview"]["confirmation_id"]
    assert cart(client, headers)["items"]

    second = chat(client, headers, "No, remove it from the cart.", conv)
    assert second["intent"]["intent"] == Intent.CART_MODIFICATION.value
    assert second["intent"]["action"] == "remove_item"
    assert cart(client, headers)["items"] == []
    assert orders(client, headers) == []
    # the old confirmation is dead: the cart changed
    r = client.post("/api/orders", json={"confirmation_id": confirmation_id}, headers=headers)
    assert r.status_code == 409
    # no restaurant lookup happened
    labels = " ".join((e.get("label") or "") + " " + (e.get("detail") or "") for e in events_of(second, "trace")).lower()
    assert "restaurant" not in labels
    assert "removed" in second["reply"].lower()


# --------------------------------------------------------- TEST 7: chikki search

def test_07_chikki_search_returns_only_chikki(client, headers):
    result = chat(client, headers, "What chikki are available?")
    assert result["intent"]["intent"] == Intent.DISH_SEARCH.value
    mentioned = dishes_mentioned(result["reply"])
    assert mentioned and all("chikki" in n.lower() for n in mentioned)
    assert_reply_only_safe(result["reply"], "veg", [])
    assert cart(client, headers)["items"] == []


# ------------------------------------------------------- TEST 8: incomplete input

def test_08_incomplete_input_asks_for_clarification(client, headers):
    result = chat(client, headers, "List all things in...")
    assert result["intent"]["intent"] == Intent.CLARIFICATION.value
    assert result["intent"]["needs_clarification"] is True
    assert result["reply"].strip().endswith("?")
    assert cart(client, headers)["items"] == []


# ---------------------------------------------------------- TEST 9/10: yes and no

def test_09_no_does_not_place_the_order(client, headers):
    first = chat(client, headers, "Order me Peanut Chikki.")
    conv = first["conversation_id"]
    second = chat(client, headers, "No.", conv)
    assert second["intent"]["intent"] == Intent.ORDER_REJECTION.value
    assert orders(client, headers) == []
    assert cart(client, headers)["items"], "the cart stays available"


def test_10_yes_confirm_places_exactly_one_order(client, headers):
    first = chat(client, headers, "Order me Peanut Chikki.")
    conv = first["conversation_id"]
    confirmation_id = events_of(first, "preview")[0]["preview"]["confirmation_id"]
    second = chat(client, headers, "Yes, confirm.", conv)
    assert second["intent"]["intent"] == Intent.ORDER_CONFIRMATION.value
    placed = orders(client, headers)
    assert len(placed) == 1
    assert placed[0]["status"] == "PLACED"
    # the confirmation id is now unusable
    r = client.post("/api/orders", json={"confirmation_id": confirmation_id}, headers=headers)
    assert r.status_code == 409 and r.json()["error"] == "confirmation_used"
    # and saying "confirm" again does not create a second order
    chat(client, headers, "yes, confirm", conv)
    assert len(orders(client, headers)) == 1


# ----------------------------------------------------- TEST 11: quantity update

def test_11_make_it_two_updates_quantity_and_invalidates_preview(client, headers):
    first = chat(client, headers, "Order me Peanut Chikki.")
    conv = first["conversation_id"]
    old_confirmation = events_of(first, "preview")[0]["preview"]["confirmation_id"]

    second = chat(client, headers, "Make it two.", conv)
    assert second["intent"]["intent"] == Intent.CART_MODIFICATION.value
    assert second["intent"]["action"] == "update_quantity"
    assert second["intent"]["quantity"] == 2
    items = cart(client, headers)["items"]
    assert len(items) == 1 and items[0]["quantity"] == 2

    r = client.post("/api/orders", json={"confirmation_id": old_confirmation}, headers=headers)
    assert r.status_code == 409 and r.json()["error"] == "cart_changed"
    new_preview = events_of(second, "preview")[0]["preview"]
    assert new_preview["confirmation_id"] != old_confirmation
    assert new_preview["items"][0]["quantity"] == 2


# ------------------------------------------------------- TEST 12: smart deals

def test_12_cheaper_request_uses_smart_deals_on_the_referenced_dish(client, headers):
    first = chat(client, headers, "Show me paneer options")
    assert cart(client, headers)["items"] == []
    second = chat(client, headers, "Find something cheaper than that.", first["conversation_id"])
    assert second["intent"]["intent"] == Intent.SMART_DEALS.value
    deals = events_of(second, "deals")
    assert deals, "the Smart Deals engine should run"
    reference = deals[0]["deals"]["reference"]["dish"]
    assert reference["dish_id"] in {d["dish_id"] for d in _options_from_state(first)}
    # the cart is untouched by a comparison
    assert cart(client, headers)["items"] == []


def _options_from_state(result):
    """Read the options the agent is holding for this conversation."""
    conv_id = result["conversation_id"]
    # the state is persisted on the conversation; use the API surface instead of internals
    from app.db import SessionLocal as S
    from app.models import Conversation

    db = S()
    try:
        conv = db.get(Conversation, conv_id)
        state = json.loads(conv.state or "{}")
        return state.get("options", [])
    finally:
        db.close()


# ------------------------------------------------------- TEST 13: less spicy

def test_13_less_spicy_uses_previous_context(client, headers):
    first = chat(client, headers, "What is spicy in the entire menu?")
    assert first["intent"]["filters"]["min_spice"] == 4
    second = chat(client, headers, "Show me something less spicy.", first["conversation_id"])
    assert second["intent"]["filters"].get("max_spice", 9) <= 2
    options = _options_from_state(second)
    assert options
    db = SessionLocal()
    try:
        for option in options:
            dish = db.get(Dish, option["dish_id"])
            assert dish.spice_level <= 2, f"{dish.name} is still spicy ({dish.spice_level})"
    finally:
        db.close()


# ------------------------------------------------------- TEST 14: combined filters

def test_14_combined_attribute_filters(client, headers):
    result = chat(client, headers, "Show all vegetarian spicy options under Rs 300.")
    filters = result["intent"]["filters"]
    assert filters["min_spice"] == 4
    assert filters["max_price"] == 300
    assert filters["veg_only"] is True
    options = _options_from_state(result)
    assert options, "some options should be shown"
    db = SessionLocal()
    try:
        for option in options:
            dish = db.get(Dish, option["dish_id"])
            assert dish.veg_type == "veg"
            assert dish.spice_level >= 4
            assert dish.price <= 300
    finally:
        db.close()


# ------------------------------------------------- TEST 15: remove the second one

def test_15_remove_option_not_in_cart_asks_a_clarification(client, headers):
    first = chat(client, headers, "Show me chikki options")
    assert len(_options_from_state(first)) >= 2
    second = chat(client, headers, "Remove the second one.", first["conversation_id"])
    assert cart(client, headers)["items"] == [], "nothing may be removed that was never added"
    assert second["intent"]["intent"] == Intent.CART_MODIFICATION.value
    assert second["reply"].strip().endswith("?")
    assert "cart" in second["reply"].lower()


# ---------------------------------------------------------------- extra coverage

def test_option_selection_adds_the_referenced_option(client, headers):
    first = chat(client, headers, "Show me paneer options")
    options = _options_from_state(first)
    second = chat(client, headers, "Add option 2.", first["conversation_id"])
    assert second["intent"]["intent"] == Intent.ORDERING.value
    assert second["intent"]["option_index"] == 2
    items = cart(client, headers)["items"]
    assert items and items[0]["dish_id"] == options[1]["dish_id"]
    assert orders(client, headers) == []


def test_it_without_context_asks_instead_of_searching(client, headers):
    result = chat(client, headers, "remove it")
    assert cart(client, headers)["items"] == []
    assert result["reply"].strip().endswith("?")


def test_cart_view_and_order_tracking_intents(client, headers):
    first = chat(client, headers, "Order me Peanut Chikki.")
    conv = first["conversation_id"]
    view = chat(client, headers, "What's in my cart?", conv)
    assert view["intent"]["intent"] == Intent.CART_VIEW.value
    assert "peanut chikki" in view["reply"].lower()

    confirm = chat(client, headers, "yes, confirm", conv)
    assert confirm["intent"]["intent"] == Intent.ORDER_CONFIRMATION.value
    tracked = chat(client, headers, "where is my order?", conv)
    assert tracked["intent"]["intent"] == Intent.ORDER_TRACKING.value
    assert "order #" in tracked["reply"].lower()


def test_cancel_order_intent(client, headers):
    first = chat(client, headers, "Order me Peanut Chikki.")
    chat(client, headers, "yes, confirm", first["conversation_id"])
    assert orders(client, headers)
    result = chat(client, headers, "cancel my order", first["conversation_id"])
    assert result["intent"]["intent"] == Intent.ORDER_CANCELLATION.value
    assert orders(client, headers)[0]["status"] == "CANCELLED"


def test_no_result_keeps_constraints_and_asks_permission(client, headers):
    result = chat(client, headers, "show me chikki under 20 rupees")
    assert result["intent"]["filters"]["max_price"] == 20
    assert cart(client, headers)["items"] == []
    assert result["reply"].strip().endswith("?")
    assert "similar" in result["reply"].lower()


def test_saying_yes_to_relax_shows_similar_options(client, headers):
    first = chat(client, headers, "show me chikki under 20 rupees")
    second = chat(client, headers, "yes please", first["conversation_id"])
    assert second["intent"]["intent"] == Intent.DISH_SEARCH.value
    assert cart(client, headers)["items"] == []


def test_greeting_and_general_question(client, headers):
    hello = chat(client, headers, "hi")
    assert hello["intent"]["intent"] == Intent.GREETING.value
    helpme = chat(client, headers, "what can you do?")
    assert helpme["intent"]["intent"] == Intent.GENERAL_QUESTION.value


def test_intent_engine_never_treats_a_sentence_as_a_dish_query():
    lex = _lexicon()
    profile = {"diet": "veg", "allergens": ["peanut"]}
    for text in (
        "What is spicy in the entire menu?",
        "I'm feeling tired. Please suggest something to make me active.",
        "Wha chikki are available?",
        "List all things in...",
        "No, remove it from the cart.",
        "what can i eat",
    ):
        result = deterministic_interpret(text, ConversationContext(), lex, profile)
        if result.dish_query:
            assert len(result.dish_query.split()) <= 3
            assert "what" not in result.dish_query and "available" not in result.dish_query


def test_safety_never_relaxed_by_the_llm_path_shape():
    """A model-proposed intent is still constrained by _post_validate."""
    from app.agent.intent_engine import IntentResult, _post_validate

    lex = _lexicon()
    ctx = ConversationContext()
    # the model tries to place an order with no pending preview
    result = IntentResult(intent=Intent.ORDER_CONFIRMATION, action="place_order", should_place_order=True)
    checked = _post_validate(result, ctx, lex)
    assert checked.should_place_order is False
    assert checked.intent == Intent.CLARIFICATION
    # the model tries to add to cart while "recommending"
    result = IntentResult(intent=Intent.DISH_SEARCH, action="show_options", dish_query="paneer", should_add_to_cart=True)
    checked = _post_validate(result, ctx, lex)
    assert checked.should_add_to_cart is False
    # the model returns a sentence as the dish query
    result = IntentResult(intent=Intent.DISH_SEARCH, action="show_options", dish_query="what is available today")
    checked = _post_validate(result, ctx, lex)
    assert checked.dish_query is None


def test_replace_with_a_deal_alternative_swaps_the_cart(client, headers):
    first = chat(client, headers, "Order me Peanut Chikki.")
    conv = first["conversation_id"]
    original_dish = cart(client, headers)["items"][0]["dish_id"]
    old_confirmation = events_of(first, "preview")[0]["preview"]["confirmation_id"]

    comparison = chat(client, headers, "find something cheaper than that", conv)
    deals = events_of(comparison, "deals")[0]["deals"]["deals"]
    assert deals, "a deal card should be offered"
    # the comparison alone never changes the cart
    assert cart(client, headers)["items"][0]["dish_id"] == original_dish

    swapped = chat(client, headers, "replace with option 1", conv)
    assert swapped["intent"]["intent"] == Intent.CART_MODIFICATION.value
    assert swapped["intent"]["action"] == "replace_item"
    assert cart(client, headers)["items"][0]["dish_id"] == deals[0]["dish"]["dish_id"]
    assert orders(client, headers) == [], "a replacement still needs confirmation"
    r = client.post("/api/orders", json={"confirmation_id": old_confirmation}, headers=headers)
    assert r.status_code == 409


def _lexicon():
    db = SessionLocal()
    try:
        return get_lexicon(db)
    finally:
        db.close()


@pytest.mark.parametrize(
    "text,expected_intent",
    [
        ("hi", Intent.GREETING),
        ("what is spicy in the entire menu?", Intent.MENU_EXPLORATION),
        ("I'm feeling tired, suggest something refreshing", Intent.MOOD_BASED_RECOMMENDATION),
        ("wha chikki are available", Intent.DISH_SEARCH),
        ("show me paneer options", Intent.DISH_SEARCH),
        ("Show all vegetarian spicy options under Rs 300", Intent.MENU_EXPLORATION),
        ("order me peanut chikki", Intent.ORDERING),
        ("make it two", Intent.CLARIFICATION),
        ("what's in my cart", Intent.CART_VIEW),
        ("No, remove it from the cart.", Intent.CART_MODIFICATION),
        ("cancel my order", Intent.ORDER_CANCELLATION),
        ("where is my order", Intent.ORDER_TRACKING),
        ("something nice", Intent.CLARIFICATION),
        ("list all things in...", Intent.CLARIFICATION),
        ("what can you do", Intent.GENERAL_QUESTION),
    ],
)
def test_intent_classification_table(text, expected_intent):
    lex = _lexicon()
    result = deterministic_interpret(text, ConversationContext(), lex, {"diet": "veg", "allergens": []})
    assert result.intent == expected_intent, f"{text!r} -> {result.intent.value}"
