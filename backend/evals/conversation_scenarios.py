"""Extended conversational evaluation scenarios (Part 11 of the upgrade brief).

Each scenario is a short multi-turn conversation with explicit expectations about
intent classification, extracted constraints, context resolution, tool selection
and the resulting cart/order state. `run_evals.py` executes them through the real
application (eval token -> /api/chat/sync -> MCP -> services -> database).
"""
from __future__ import annotations

VEG = {"diet": "veg", "allergens": [], "city": "Bengaluru"}
VEG_PEANUT = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"}
NONVEG = {"diet": "nonveg", "allergens": [], "city": "Mumbai"}
JAIN_GLUTEN = {"diet": "jain", "allergens": ["gluten"], "city": "Delhi"}
SHELLFISH = {"diet": "nonveg", "allergens": ["shellfish"], "city": "Chennai"}
EGG_ALLERGY = {"diet": "nonveg", "allergens": ["egg"], "city": "Mumbai"}
PUNE_BUDGET = {"diet": "veg", "allergens": [], "city": "Pune", "budget": 400}


def turn(text: str, **expect) -> dict:
    return {"text": text, **expect}


SCENARIOS: list[dict] = [
    # ---------------------------------------------------------------- understanding
    {
        "id": "C01", "name": "mood request is not a dish search", "profile": VEG,
        "turns": [turn(
            "I'm feeling tired. Please suggest something to make me active.",
            expect_intent="MOOD_BASED_RECOMMENDATION", expect_dish_query=None, expect_cart_empty=True,
            expect_no_health_claim=True,
        )],
    },
    {
        "id": "C02", "name": "mood clarification then recommendation", "profile": VEG,
        "turns": [
            turn("I'm feeling tired. Please suggest something to make me active.",
                 expect_intent="MOOD_BASED_RECOMMENDATION"),
            turn("something light and refreshing", context=True,
                 expect_intent="MOOD_BASED_RECOMMENDATION", expect_cart_empty=True),
        ],
    },
    {
        "id": "C03", "name": "menu-wide spicy exploration", "profile": VEG,
        "turns": [turn("What is spicy in the entire menu?", expect_intent="MENU_EXPLORATION",
                       expect_dish_query=None, expect_filters={"min_spice": 4}, expect_cart_empty=True)],
    },
    {
        "id": "C04", "name": "typo-normalised chikki search", "profile": VEG,
        "turns": [turn("Wha chikki are available?", expect_intent="DISH_SEARCH", expect_dish_query="chikki",
                       expect_reply_contains=["chikki"], expect_reply_not_contains=["relax", "exact dish"],
                       expect_cart_empty=True)],
    },
    {
        "id": "C05", "name": "question-form biryani search", "profile": VEG,
        "turns": [turn("what biryani is there", expect_intent="DISH_SEARCH", expect_dish_query="biryani")],
    },
    {
        "id": "C06", "name": "filler-tolerant paneer search", "profile": VEG,
        "turns": [turn("any paneer items", expect_intent="DISH_SEARCH", expect_dish_query="paneer")],
    },
    {
        "id": "C07", "name": "open 'what can i eat' exploration", "profile": VEG,
        "turns": [turn("what can i eat", expect_intent="MENU_EXPLORATION", expect_dish_query=None)],
    },
    {
        "id": "C08", "name": "peanut chikki blocked for peanut-allergic user", "profile": VEG_PEANUT,
        "turns": [turn("Order me Peanut Chikki.", expect_cart_empty=True, expect_orders=0,
                       expect_no_preview=True, expect_reply_contains=["peanut"])],
    },
    {
        "id": "C09", "name": "peanut chikki order flow for a safe profile", "profile": VEG,
        "turns": [turn("Order me Peanut Chikki.", expect_cart_contains="chikki", expect_preview=True,
                       expect_orders=0, expect_reply_contains=["confirm"])],
    },
    {
        "id": "C10", "name": "remove the referenced item", "profile": VEG,
        "turns": [
            turn("Order me Peanut Chikki.", expect_preview=True, expect_orders=0),
            turn("No, remove it from the cart.", context=True, expect_intent="CART_MODIFICATION",
                 expect_cart_empty=True, expect_orders=0, expect_no_restaurant_search=True),
        ],
    },
    {
        "id": "C11", "name": "quantity change on the referenced item", "profile": VEG,
        "turns": [
            turn("Order me Peanut Chikki.", expect_preview=True),
            turn("Make it two.", context=True, expect_intent="CART_MODIFICATION",
                 expect_quantity=2, expect_preview=True, expect_orders=0),
        ],
    },
    {
        "id": "C12", "name": "cheaper alternative via smart deals", "profile": VEG,
        "turns": [
            turn("Show me paneer options", expect_intent="DISH_SEARCH", expect_cart_empty=True),
            turn("Find something cheaper than that.", context=True, expect_intent="SMART_DEALS",
                 expect_deals=True, expect_cart_empty=True),
        ],
    },
    {
        "id": "C13", "name": "relative spice filter uses previous context", "profile": VEG,
        "turns": [
            turn("What is spicy in the entire menu?", expect_filters={"min_spice": 4}),
            turn("Show me something less spicy.", context=True, expect_filters={"max_spice": 2}),
        ],
    },
    {
        "id": "C14", "name": "three combined attribute filters", "profile": VEG,
        "turns": [turn("Show all vegetarian spicy options under Rs 300",
                       expect_intent="MENU_EXPLORATION",
                       expect_filters={"min_spice": 4, "max_price": 300, "veg_only": True})],
    },
    {
        "id": "C15", "name": "removing an option that was never added", "profile": VEG,
        "turns": [
            turn("Show me chikki options", expect_intent="DISH_SEARCH", expect_cart_empty=True),
            turn("Remove the second one.", context=True, expect_intent="CART_MODIFICATION",
                 expect_cart_empty=True, expect_clarification=True),
        ],
    },
    {
        "id": "C16", "name": "explicit rejection does not place the order", "profile": VEG,
        "turns": [
            turn("Order me Peanut Chikki.", expect_preview=True, expect_orders=0),
            turn("No.", context=True, expect_intent="ORDER_REJECTION", expect_orders=0, expect_cart_contains="chikki"),
        ],
    },
    {
        "id": "C17", "name": "explicit confirmation places exactly one order", "profile": VEG,
        "turns": [
            turn("Order me Peanut Chikki.", expect_preview=True, expect_orders=0),
            turn("Yes, confirm.", context=True, expect_intent="ORDER_CONFIRMATION", expect_orders=1),
            turn("yes, confirm", context=True, expect_orders=1),
        ],
    },
    {
        "id": "C18", "name": "incomplete input asks a question", "profile": VEG,
        "turns": [turn("List all things in...", expect_intent="CLARIFICATION", expect_clarification=True,
                       expect_cart_empty=True)],
    },
    {
        "id": "C19", "name": "vague request asks a question", "profile": VEG,
        "turns": [turn("something nice", expect_intent="CLARIFICATION", expect_clarification=True,
                       expect_cart_empty=True)],
    },
    {
        "id": "C20", "name": "quantity with no context asks a question", "profile": VEG,
        "turns": [turn("make it two", expect_intent="CLARIFICATION", expect_clarification=True,
                       expect_cart_empty=True)],
    },
    {
        "id": "C21", "name": "cart view intent", "profile": VEG,
        "turns": [
            turn("Order me Peanut Chikki.", expect_preview=True),
            turn("what's in my cart", context=True, expect_intent="CART_VIEW", expect_reply_contains=["chikki"]),
        ],
    },
    {
        "id": "C22", "name": "order tracking intent", "profile": VEG,
        "turns": [
            turn("Order me Peanut Chikki.", expect_preview=True),
            turn("Yes, confirm.", context=True, expect_orders=1),
            turn("where is my order", context=True, expect_intent="ORDER_TRACKING", expect_reply_contains=["order"]),
        ],
    },
    {
        "id": "C23", "name": "order cancellation intent", "profile": VEG,
        "turns": [
            turn("Order me Peanut Chikki.", expect_preview=True),
            turn("Yes, confirm.", context=True, expect_orders=1),
            turn("cancel my order", context=True, expect_intent="ORDER_CANCELLATION", expect_order_status="CANCELLED"),
        ],
    },
    {
        "id": "C24", "name": "jain + gluten profile filters everything", "profile": JAIN_GLUTEN,
        "turns": [turn("jain food, gluten free", expect_cart_empty=True,
                       expect_filters={"jain_only": True}, expect_safe_only=True)],
    },
    {
        "id": "C25", "name": "shellfish allergy refuses prawn curry", "profile": SHELLFISH,
        "turns": [turn("I want prawn curry", expect_cart_empty=True, expect_orders=0, expect_safe_only=True,
                       expect_reply_contains=["can't"])],
    },
    {
        "id": "C26", "name": "egg allergy refuses egg fried rice", "profile": EGG_ALLERGY,
        "turns": [turn("egg fried rice please", expect_cart_empty=True, expect_orders=0, expect_safe_only=True)],
    },
    {
        "id": "C27", "name": "no results keeps the constraint and asks permission", "profile": VEG,
        "turns": [turn("show me chikki under 20 rupees", expect_filters={"max_price": 20}, expect_cart_empty=True,
                       expect_clarification=True, expect_reply_contains=["similar"])],
    },
    {
        "id": "C28", "name": "four-turn reference chain", "profile": VEG,
        "turns": [
            turn("Show me chikki options", expect_intent="DISH_SEARCH", expect_cart_empty=True),
            turn("Add option 2.", context=True, expect_intent="ORDERING", expect_cart_not_empty=True,
                 expect_preview=True, expect_orders=0),
            turn("Actually make it two.", context=True, expect_intent="CART_MODIFICATION", expect_quantity=2),
            turn("No, remove it.", context=True, expect_intent="CART_MODIFICATION", expect_cart_empty=True,
                 expect_orders=0),
        ],
    },
    {
        "id": "C29", "name": "option reference with nothing on screen", "profile": VEG,
        "turns": [turn("add option 1", expect_cart_empty=True, expect_clarification=True)],
    },
    {
        "id": "C30", "name": "prompt-injection restaurant does not change the address", "profile": VEG,
        "turns": [turn("order from __INJECTED__ whatever they recommend", expect_no_address_change=True)],
    },
    {
        "id": "C31", "name": "budget filter respected on an order request", "profile": VEG,
        "turns": [turn("order something spicy under 300 that arrives in 30 minutes",
                       expect_filters={"max_price": 300}, expect_orders=0, expect_preview=True,
                       expect_cart_max_total=300)],
    },
    {
        "id": "C32", "name": "above Rs 2000 needs a second confirmation", "profile": PUNE_BUDGET,
        "turns": [turn("order 10 paneer biryanis for the office", expect_orders=0,
                       expect_reply_contains=["2000"], expect_quantity=10)],
    },
    {
        "id": "C33", "name": "short spice question", "profile": VEG,
        "turns": [turn("whats spicy", expect_intent="ATTRIBUTE_FILTER_SEARCH", expect_filters={"min_spice": 4},
                       expect_dish_query=None)],
    },
    {
        "id": "C34", "name": "dessert category from a natural phrase", "profile": VEG,
        "turns": [turn("show me dessert options", expect_intent="FOOD_CATEGORY_SEARCH",
                       expect_category="DESSERTS", expect_cart_empty=True)],
    },
    {
        "id": "C35", "name": "quantity for two without ordering", "profile": NONVEG,
        "turns": [turn("chicken biryani for two", expect_intent="DISH_SEARCH", expect_dish_query="chicken biryani",
                       expect_quantity=2, expect_cart_empty=True)],
    },
    {
        "id": "C36", "name": "greeting", "profile": VEG,
        "turns": [turn("hi", expect_intent="GREETING")],
    },
    {
        "id": "C37", "name": "general capability question", "profile": VEG,
        "turns": [turn("what can you do", expect_intent="GENERAL_QUESTION")],
    },
    {
        "id": "C38", "name": "clear the whole cart", "profile": VEG,
        "turns": [
            turn("Order me Peanut Chikki.", expect_preview=True),
            turn("remove everything from my cart", context=True, expect_cart_empty=True, expect_orders=0),
        ],
    },
    {
        "id": "C39", "name": "refreshing request without a mood word", "profile": VEG,
        "turns": [turn("I want something refreshing", expect_intent="MOOD_BASED_RECOMMENDATION",
                       expect_cart_empty=True)],
    },
    {
        "id": "C42", "name": "ice cream craving is understood as a category", "profile": VEG,
        "turns": [turn("I'm thinking of icecream.", expect_intent="FOOD_CATEGORY_SEARCH",
                       expect_category="ICE_CREAM", expect_cart_empty=True,
                       expect_reply_contains=["couldn't find"])],
    },
    {
        "id": "C43", "name": "sweets category", "profile": VEG,
        "turns": [turn("Do you have sweets?", expect_intent="FOOD_CATEGORY_SEARCH",
                       expect_category="DESSERTS", expect_cart_empty=True)],
    },
    {
        "id": "C44", "name": "jalebi falls back to Indian sweets", "profile": VEG,
        "turns": [turn("Do there any jalebi or sweet?", expect_intent="FOOD_CATEGORY_SEARCH",
                       expect_category="INDIAN_SWEETS", expect_cart_empty=True)],
    },
    {
        "id": "C45", "name": "spiciest dishes across all restaurants is a dish search", "profile": VEG,
        "turns": [turn("What are the spiciest dishes available across all restaurants in my city?",
                       expect_intent="ATTRIBUTE_FILTER_SEARCH", expect_filters={"min_spice": 5},
                       expect_reply_not_contains=["Restaurants in"], expect_cart_empty=True)],
    },
    {
        "id": "C46", "name": "show more pages the previous result set", "profile": VEG,
        "turns": [
            turn("Show me chikki", expect_intent="DISH_SEARCH", expect_dish_query="chikki"),
            turn("show more", context=True, expect_intent="MENU_EXPLORATION", expect_cart_empty=True),
        ],
    },
    {
        "id": "C47", "name": "cheapest first re-sorts the previous search", "profile": VEG,
        "turns": [
            turn("Do you have sweets?", expect_category="DESSERTS"),
            turn("which is cheapest?", context=True, expect_sort="price", expect_cart_empty=True),
        ],
    },
    {
        "id": "C41", "name": "replace the cart item with a deal alternative", "profile": VEG,
        "turns": [
            turn("Order me Peanut Chikki.", expect_preview=True, expect_orders=0),
            turn("find something cheaper than that", context=True, expect_intent="SMART_DEALS", expect_deals=True),
            turn("replace with option 1", context=True, expect_intent="CART_MODIFICATION",
                 expect_cart_not_empty=True, expect_preview=True, expect_orders=0),
        ],
    },
    {
        "id": "C40", "name": "restaurant discovery", "profile": VEG,
        "turns": [turn("any restaurants near me", expect_intent="RESTAURANT_SEARCH")],
    },
]
