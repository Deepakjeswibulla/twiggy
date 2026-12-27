"""Genie executor: IntentResult -> MCP tool calls -> natural language reply.

The executor never guesses intent - it receives a validated `IntentResult` from
the intent engine and maps it onto the shared commerce tools. Every state change
goes through the MCP server, so diet, allergen, availability and confirmation
rules are enforced in one place for both the Sarvam and the deterministic path.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..config import settings
from . import dish_resolver
from .food_categories import category_for_dish_word, get_category
from .intent_engine import ConversationContext, Filters, Intent, IntentResult
from .mcp_client import McpToolClient, ToolCallFailed

# Soft preference hints used for mood-based recommendations. These only re-rank
# dishes that are already compatible; they never override diet/allergen rules and
# never claim a health effect.
MOOD_PREFERENCES: dict[str, dict[str, Any]] = {
    "light": {"cuisines": ["Healthy", "South Indian", "Desserts"], "max_spice": 2, "keywords": ["salad", "chaat", "soup", "idli", "upma", "fruit", "sprouts"]},
    "refreshing": {"cuisines": ["Healthy", "South Indian", "Desserts"], "max_spice": 2, "keywords": ["salad", "chaat", "fruit", "lassi", "cool"]},
    "healthy": {"cuisines": ["Healthy"], "max_spice": 3, "keywords": ["salad", "sprouts", "millet", "quinoa", "khichdi"]},
    "energizing": {"cuisines": ["Healthy", "North Indian"], "max_spice": 3, "keywords": ["paneer", "sprouts", "egg", "chicken", "dal", "khichdi", "thali"]},
    "filling": {"cuisines": ["Biryani", "North Indian", "Street Food"], "max_spice": 5, "keywords": ["biryani", "thali", "paratha", "naan", "pav"]},
    "comfort": {"cuisines": ["North Indian", "South Indian", "Street Food"], "max_spice": 5, "keywords": ["dal", "khichdi", "dosa", "idli", "pav", "curry"]},
    "warm": {"cuisines": ["North Indian", "South Indian"], "max_spice": 5, "keywords": ["soup", "dal", "khichdi", "curry", "thali"]},
    "cooling": {"cuisines": ["Desserts"], "max_spice": 2, "keywords": ["lassi", "custard", "kulfi", "rasmalai", "fruit"]},
    "sweet": {"cuisines": ["Desserts"], "max_spice": 5, "keywords": ["jamun", "rasmalai", "custard", "chikki", "kulfi"]},
    "quick": {"cuisines": [], "max_spice": 5, "keywords": []},
}

# how many options one reply shows; "show more" pages through the ranked result set
PAGE_SIZE = 4

OUTCOME_LABELS = {
    "light": "something light",
    "refreshing": "something refreshing",
    "healthy": "something on the healthier side",
    "energizing": "something more substantial",
    "filling": "something filling",
    "comfort": "something comforting",
    "warm": "something warm",
    "cooling": "something cooling",
    "sweet": "something sweet",
    "quick": "something quick",
}


def cart_snapshot(cart: dict) -> list[dict]:
    """Compact restorable snapshot of the cart contents."""
    return [{"dish_id": i["dish_id"], "quantity": i["quantity"], "name": i["name"]} for i in cart.get("items", [])]


def inr(value: float | int | None) -> str:
    if value is None:
        return "—"
    return f"₹{round(float(value))}"


class GenieExecutor:
    """Runs one interpreted intent against the MCP commerce tools."""

    def __init__(self, client: McpToolClient, ctx: ConversationContext, profile: dict[str, Any], emit):
        self.client = client
        self.ctx = ctx
        self.profile = profile
        self.emit = emit
        self.trace_counter = 0
        self._labels: dict[int, str] = {}

    # ------------------------------------------------------------------ tracing
    async def trace(self, label: str, detail: str | None = None, *, done: bool = False) -> int:
        self.trace_counter += 1
        self._labels[self.trace_counter] = label
        await self.emit({"type": "trace", "id": self.trace_counter, "label": label,
                         "status": "done" if done else "running", "detail": detail})
        return self.trace_counter

    async def trace_done(self, tid: int, detail: str | None = None) -> None:
        await self.emit({"type": "trace", "id": tid, "label": self._labels.get(tid, "Working…"),
                         "status": "done", "detail": detail})

    async def tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self.client.call_tool(name, arguments or {})

    # -------------------------------------------------------------------- helpers
    @staticmethod
    def _describe(options: list[dict], limit: int = 3) -> str:
        lines = []
        for index, option in enumerate(options[:limit], start=1):
            rating = option.get("rating")
            restaurant_rating = option.get("restaurant_rating")
            rating_text = f" · ★ {rating}" if rating is not None else ""
            restaurant_text = option.get("restaurant_name") or ""
            lines.append(
                f"{index}. {option['name']} — {inr(option['price'])} · {restaurant_text}{rating_text} · about "
                f"{option.get('eta_minutes', '?')} min"
            )
        return "\n".join(lines)

    @staticmethod
    def _option_from_dish(dish: dict, restaurant: dict | None = None) -> dict:
        restaurant = restaurant or {}
        return {
            "dish_id": dish.get("dish_id") or dish.get("id"),
            "name": dish["name"],
            "price": dish["price"],
            "rating": dish.get("rating"),
            "veg_type": dish.get("veg_type"),
            "spice_level": dish.get("spice_level"),
            "allergens": dish.get("allergens", []),
            "prep_minutes": dish.get("prep_minutes"),
            "eta_minutes": dish.get("eta_minutes"),
            "restaurant_id": dish.get("restaurant_id") or restaurant.get("id"),
            "restaurant_name": dish.get("restaurant_name") or restaurant.get("name"),
            "restaurant_rating": restaurant.get("rating"),
        }

    def _set_options(self, options: list[dict]) -> None:
        self.ctx.options = options[:5]
        if self.ctx.options:
            self.ctx.last_dish = self.ctx.options[0]

    def _remember_filters(self, filters: Filters) -> None:
        self.ctx.last_filters = filters.as_search_args()

    # ------------------------------------------------------------- action history
    def _push_action(self, kind: str, before: list[dict], after: list[dict], dish: dict | None = None,
                     note: str = "") -> None:
        """Remember one assistant cart mutation so a rejected action can be rolled back."""
        entry = {
            "kind": kind,
            "dish_id": (dish or {}).get("dish_id"),
            "name": (dish or {}).get("name"),
            "before": before,
            "after": after,
            "request": self.ctx.last_request,
            "at": datetime.now(timezone.utc).isoformat(),
            "note": note,
        }
        self.ctx.actions = (list(self.ctx.actions or [])[-9:]) + [entry]

    async def _restore_cart(self, snapshot: list[dict]) -> dict:
        """Bring the cart back to a snapshot using the normal MCP cart tools."""
        cart = await self.tool("view_cart", {})
        wanted = {entry["dish_id"]: int(entry["quantity"]) for entry in snapshot}
        for item in list(cart.get("items", [])):
            if item["dish_id"] not in wanted:
                cart = await self.tool("remove_from_cart", {"dish_id": item["dish_id"]})
        for dish_id, quantity in wanted.items():
            present = next((i for i in cart.get("items", []) if i["dish_id"] == dish_id), None)
            if present is None:
                cart = await self.tool("add_to_cart", {"dish_id": dish_id, "quantity": quantity})
            elif present["quantity"] != quantity:
                cart = await self.tool("update_cart_item", {"dish_id": dish_id, "quantity": quantity})
        return cart

    # ----------------------------------------------------------------------- run
    async def run(self, intent: IntentResult) -> str:
        self.ctx.last_intent = intent.intent.value
        handler = {
            Intent.GREETING: self._greet,
            Intent.GENERAL_QUESTION: self._general,
            Intent.CLARIFICATION: self._clarify,
            Intent.DISH_SEARCH: self._show_dishes,
            Intent.FOOD_CATEGORY_SEARCH: self._category_search,
            Intent.MENU_EXPLORATION: self._show_dishes,
            Intent.ATTRIBUTE_FILTER_SEARCH: self._show_dishes,
            Intent.FOOD_RECOMMENDATION: self._show_dishes,
            Intent.MOOD_BASED_RECOMMENDATION: self._mood,
            Intent.ORDERING: self._order,
            Intent.RESTAURANT_SEARCH: self._restaurant_dispatch,
            Intent.SMART_DEALS: self._deals,
            Intent.COMPARISON: self._deals,
            Intent.CART_VIEW: self._view_cart,
            Intent.CART_MODIFICATION: self._cart_modification,
            Intent.ORDER_CONFIRMATION: self._place_order,
            Intent.ORDER_REJECTION: self._reject,
            Intent.ORDER_TRACKING: self._track,
            Intent.ORDER_CANCELLATION: self._cancel,
        }.get(intent.intent, self._clarify)
        return await handler(intent)

    # ------------------------------------------------------------------ handlers
    async def _restaurant_dispatch(self, intent: IntentResult) -> str:
        if intent.action == "restaurant_menu" or intent.restaurant_name:
            return await self._restaurant_menu(intent)
        return await self._restaurants(intent)

    async def _greet(self, intent: IntentResult) -> str:
        usual = await self._usual_order()
        if usual:
            return (
                f"Welcome back! Your usual is {usual['name']} from {usual['restaurant']} — want that again? "
                'Just say "order my usual", or tell me what you feel like today.'
            )
        return (
            "Hi! Tell me what you feel like eating and I'll find it, check it against your diet and allergies, "
            "and show you a preview before anything is ordered. For example: \"spicy veg under ₹300 that "
            "arrives in 30 minutes\"."
        )

    async def _general(self, intent: IntentResult) -> str:
        return (
            "I'm Genie — I search Twiggy's restaurants, filter every dish against your diet and allergens, "
            "compare better-value options and place an order only after you approve the preview. You can ask "
            "me things like \"what's spicy on the menu\", \"show me chikki\", \"something light for lunch\", or "
            "\"find something cheaper\"."
        )

    async def _usual_order(self) -> dict | None:
        """The dish the user has ordered most often (only from real order history)."""
        try:
            listing = await self.tool("list_orders", {"limit": 20})
        except Exception:  # noqa: BLE001
            return None
        counts: dict[tuple, int] = {}
        for order in listing.get("orders", []):
            restaurant = (order.get("restaurant") or {}).get("name")
            for item in order.get("items", []):
                key = (item.get("dish_id"), item.get("name"), restaurant)
                counts[key] = counts.get(key, 0) + 1
        if not counts:
            return None
        (dish_id, name, restaurant), count = max(counts.items(), key=lambda kv: kv[1])
        if count < 2 and len(counts) > 1:
            return None
        return {"dish_id": dish_id, "name": name, "restaurant": restaurant, "count": count}

    async def _clarify(self, intent: IntentResult) -> str:
        question = intent.clarification_question or "What would you like to eat?"
        self.ctx.pending_clarification = {"kind": "open", "question": question}
        return question

    # ---- searching -----------------------------------------------------------
    # --------------------------------------------------------------- search plumbing
    def _base_args(self, filters: Filters, *, sort: str | None = None, offset: int = 0, limit: int = PAGE_SIZE + 1) -> dict[str, Any]:
        args: dict[str, Any] = {"city": self.profile.get("city"), "limit": limit, "offset": offset}
        args.update(filters.as_search_args())
        if sort:
            args["sort"] = sort
        return args

    async def _query_dishes(self, args: dict[str, Any], label: str = "Searching the menu…") -> list[dict]:
        tid = await self.trace(label)
        result = await self.tool("search_dishes", args)
        dishes = result.get("dishes", [])
        await self.trace_done(tid, f"{len(dishes)} dish(es) you can eat")
        return dishes

    def _remember_search(self, kind: str, *, query: str | None = None, category: str | None = None,
                         filters: Filters | None = None, sort: str | None = None, offset: int = 0) -> None:
        self.ctx.last_search = {
            "kind": kind, "query": query, "category": category,
            "filters": (filters or Filters()).model_dump(), "sort": sort or "rating", "offset": offset,
        }

    def _apply_search_context(self, intent: IntentResult) -> tuple[str | None, str | None]:
        """Continue the previous search when the user only refined it (e.g. 'only vegetarian')."""
        last = self.ctx.last_search or {}
        query, category = intent.dish_query, intent.category
        if query or category:
            return query, category
        if intent.refine_previous and last.get("kind") in ("dish", "category") and (
            last.get("query") or last.get("category")
        ):
            return last.get("query"), last.get("category")
        return query, category

    def _present(self, options: list[dict], header: str, *, has_more: bool = False,
                 tail: str | None = None) -> str:
        self._set_options(options)
        self.ctx.pending_clarification = None
        body = self._describe(options, len(options))
        tail = tail or 'Say "add option 1" (or any number) and I\'ll put it in your cart and show a preview.'
        if has_more:
            tail += ' Say "show more" to see the rest.'
        return f"{header}\n{body}\n\n{tail}"

    async def _search_dishes(self, intent: IntentResult, *, relax_query: bool = False) -> list[dict]:
        """Dish search through the MCP tool.

        With `relax_query` the dish wording is tried in a graded way (full phrase ->
        head noun -> other word -> any compatible dish) so a user still gets a useful
        answer. Hard filters (diet, allergens, budget, ETA) are never dropped here.
        """
        filters = intent.filters
        base = self._base_args(filters, sort=intent.sort, offset=0, limit=24)

        if not intent.dish_query:
            candidates: list[str | None] = [None]
        elif not relax_query:
            candidates = [intent.dish_query]
        else:
            tokens = intent.dish_query.split()
            candidates = [intent.dish_query] + list(reversed(tokens)) + [None]

        tid = await self.trace("Searching the menu…")
        dishes: list[dict] = []
        for candidate in candidates:
            args = dict(base)
            if candidate:
                args["query"] = candidate
            result = await self.tool("search_dishes", args)
            dishes = result.get("dishes", [])
            if dishes:
                break
        await self.trace_done(tid, f"{len(dishes)} dish(es) you can eat")
        return dishes

    # ------------------------------------------------------------------- listing
    async def _show_dishes(self, intent: IntentResult) -> str:
        if intent.action == "show_more":
            return await self._show_more(intent)
        if intent.action == "resort":
            return await self._resort(intent)
        if intent.action == "other_restaurants":
            return await self._other_restaurants(intent)

        self._remember_filters(intent.filters)
        if (
            self.ctx.last_restaurant
            and not intent.dish_query
            and not intent.category
            and not intent.filters.is_empty()
            and intent.action not in ("show_more", "resort", "other_restaurants")
        ):
            return await self._restaurant_menu(
                intent.model_copy(update={"restaurant_name": self.ctx.last_restaurant.get("name")})
            )
        query, category = self._apply_search_context(intent)
        if category and not query:
            return await self._category_search(intent.model_copy(update={"category": category}))
        if query and not intent.dish_query:
            intent = intent.model_copy(update={"dish_query": query})

        dishes = await self._search_dishes(intent)

        if not dishes and intent.dish_query:
            # a dish that exists but is blocked by the profile is a safety answer, not a search miss
            blocked = await self._blocked_explanation(intent.dish_query, intent.filters)
            if blocked:
                return blocked
            return await self._no_results(intent)

        if not dishes:
            return (
                "I couldn't find anything that fits your diet and allergy profile with those filters. "
                "Would you like me to loosen the budget or time limit a little?"
            )

        has_more = len(dishes) > PAGE_SIZE
        options = [self._option_from_dish(d) for d in dishes[:PAGE_SIZE]]
        self._remember_search("dish", query=intent.dish_query, filters=intent.filters,
                              sort=intent.sort or "rating", offset=len(options))
        header = self._result_header(intent, len(options))
        return self._present(options, header, has_more=has_more)

    async def _category_search(self, intent: IntentResult) -> str:
        """Food category ("ice cream", "sweets", "jalebi") with a proactive fallback ladder.

        exact term -> category terms -> fallback category -> honest explanation.
        Every step keeps the user's hard filters and the profile safety rules.
        """
        cat = get_category(intent.category)
        if cat is None:
            return await self._show_dishes(intent)
        self._remember_filters(intent.filters)
        term = None
        for note in intent.notes:
            if note.startswith("category term: "):
                term = note.split("category term: ", 1)[1].strip()
        sort = intent.sort or "rating"

        # 1) the exact word the user used, if it is a dish-like term ("jalebi", "ice cream")
        if term and term in cat.search_terms:
            args = self._base_args(intent.filters, sort=sort, offset=0, limit=PAGE_SIZE + 1)
            args["query"] = term
            dishes = await self._query_dishes(args, label=f"Looking for {term}…")
            if dishes:
                has_more = len(dishes) > PAGE_SIZE
                options = [self._option_from_dish(d) for d in dishes[:PAGE_SIZE]]
                self._remember_search("dish", query=term, filters=intent.filters, sort=sort, offset=len(options))
                header = (f"Here are the {term} options I can offer in {self.profile.get('city', 'your city')}."
                          f"{self._profile_note()}")
                return self._present(options, header, has_more=has_more)

        # 2) the category itself (its dish-name terms, or its dataset cuisine)
        dishes = await self._category_dishes(cat, intent.filters, sort)
        if dishes:
            has_more = len(dishes) > PAGE_SIZE
            options = [self._option_from_dish(d) for d in dishes[:PAGE_SIZE]]
            self._remember_search("category", category=cat.key, filters=intent.filters, sort=sort,
                                  offset=len(options))
            if term and term in cat.search_terms:
                header = (f"I couldn't find {term.title()} in the currently available menus, but here are some "
                          f"{cat.label} you might enjoy.{self._profile_note()}")
            else:
                header = (f"Here are the {cat.label} I can offer in "
                          f"{self.profile.get('city', 'your city')}.{self._profile_note()}")
            return self._present(options, header, has_more=has_more)

        # 3) the closest related category (still fully filtered by the profile)
        fallback_key = cat.fallback or (cat.related[0] if cat.related else None)
        if fallback_key and fallback_key != cat.key:
            fb = get_category(fallback_key)
            if fb is not None:
                dishes = await self._category_dishes(fb, intent.filters, sort)
                if dishes:
                    has_more = len(dishes) > PAGE_SIZE
                    options = [self._option_from_dish(d) for d in dishes[:PAGE_SIZE]]
                    self._remember_search("category", category=fb.key, filters=intent.filters, sort=sort,
                                          offset=len(options))
                    wanted = term.title() if (term and term in cat.search_terms) else cat.label.title()
                    header = (f"I couldn't find {wanted} in the currently available menus, but here are some "
                              f"{fb.label} that fit your profile.")
                    return self._present(options, header, has_more=has_more)

        # 4) nothing compatible anywhere near it
        self.ctx.pending_clarification = {
            "kind": "relax", "query": term or cat.label, "filters": intent.filters.model_dump(),
        }
        return (
            f"I couldn't find any {cat.label} that fits your diet and allergy profile right now. "
            "Would you like me to look at something else on the menu?"
        )

    async def _category_dishes(self, cat, filters: Filters, sort: str) -> list[dict]:
        args = self._base_args(filters, sort=sort, offset=0, limit=PAGE_SIZE + 1)
        if cat.search_terms:
            args["query_any"] = list(cat.search_terms)
        if cat.cuisine:
            args["cuisine"] = cat.cuisine
        return await self._query_dishes(args, label=f"Looking for {cat.label}…")

    async def _show_more(self, intent: IntentResult) -> str:
        last = self.ctx.last_search or {}
        if not last:
            return "There's nothing to continue yet — tell me what you'd like to search for."
        filters = Filters(**(last.get("filters") or {}))
        args = self._base_args(filters, sort=last.get("sort"), offset=int(last.get("offset") or 0),
                               limit=PAGE_SIZE + 1)
        if last.get("query"):
            args["query"] = last["query"]
        elif last.get("category"):
            cat = get_category(last["category"])
            if cat is not None:
                if cat.search_terms:
                    args["query_any"] = list(cat.search_terms)
                if cat.cuisine:
                    args["cuisine"] = cat.cuisine
        dishes = await self._query_dishes(args)
        if not dishes:
            return "That's everything I can offer for that search right now."
        has_more = len(dishes) > PAGE_SIZE
        options = [self._option_from_dish(d) for d in dishes[:PAGE_SIZE]]
        last["offset"] = int(last.get("offset") or 0) + len(options)
        self.ctx.last_search = last
        return self._present(options, "Here are more options:", has_more=has_more)

    async def _resort(self, intent: IntentResult) -> str:
        last = self.ctx.last_search or {}
        sort = intent.sort or "rating"
        if not last:
            return await self._show_dishes(intent.model_copy(update={"sort": sort}))
        filters = Filters(**(last.get("filters") or {}))
        args = self._base_args(filters, sort=sort, offset=0, limit=PAGE_SIZE + 1)
        if last.get("query"):
            args["query"] = last["query"]
        elif last.get("category"):
            cat = get_category(last["category"])
            if cat is not None:
                if cat.search_terms:
                    args["query_any"] = list(cat.search_terms)
                if cat.cuisine:
                    args["cuisine"] = cat.cuisine
        dishes = await self._query_dishes(args)
        if not dishes:
            return "I couldn't find any options for that search any more."
        has_more = len(dishes) > PAGE_SIZE
        options = [self._option_from_dish(d) for d in dishes[:PAGE_SIZE]]
        self._remember_search(last.get("kind") or "dish", query=last.get("query"),
                              category=last.get("category"), filters=filters, sort=sort, offset=len(options))
        label = {"price": "cheapest first", "rating": "highest rated first", "spice": "spiciest first",
                 "eta": "fastest first"}.get(sort, "sorted")
        return self._present(options, f"Here are the same options, {label}:", has_more=has_more)

    async def _other_restaurants(self, intent: IntentResult) -> str:
        last = self.ctx.last_search or {}
        query = last.get("query") or (self.ctx.last_dish or {}).get("name")
        if not query:
            return "Which dish should I look for at another restaurant? Show me an option first."
        args = self._base_args(intent.filters, sort="rating", offset=0, limit=PAGE_SIZE + 1)
        args["query"] = query
        dishes = await self._query_dishes(args)
        if not dishes:
            return f"I couldn't find {query.title()} at another restaurant that fits your profile right now."
        has_more = len(dishes) > PAGE_SIZE
        options = [self._option_from_dish(d) for d in dishes[:PAGE_SIZE]]
        self._remember_search("dish", query=query, filters=intent.filters, sort="rating", offset=len(options))
        return self._present(options, f"Here's where else you can get {query.title()}:", has_more=has_more)

    def _result_header(self, intent: IntentResult, count: int) -> str:
        f = intent.filters
        scope_bits: list[str] = []
        if f.min_spice is not None:
            scope_bits.append("spicy dishes" if f.min_spice >= 4 else f"dishes at spice level {f.min_spice}+")
        if f.max_spice is not None:
            scope_bits.append("mild dishes" if f.max_spice <= 2 else f"dishes up to spice level {f.max_spice}")
        if f.cuisine:
            scope_bits.append(f.cuisine)
        if f.veg_only:
            scope_bits.append("vegetarian")
        if f.max_price is not None:
            scope_bits.append(f"under {inr(f.max_price)}")
        if f.max_eta_minutes is not None:
            scope_bits.append(f"arriving within {f.max_eta_minutes} min")

        profile_note = self._profile_note()
        if intent.dish_query:
            head = f"Here are the {intent.dish_query.title()} options I can offer in {self.profile.get('city', 'your city')}"
            if scope_bits:
                head += f" ({', '.join(scope_bits)})"
            return f"{head}.{profile_note}"
        if scope_bits:
            return (f"Here's what I found across the menu in {self.profile.get('city', 'your city')} — "
                    f"{', '.join(scope_bits)}.{profile_note}")
        return f"Here are some options from the menu in {self.profile.get('city', 'your city')}.{profile_note}"

    def _profile_note(self) -> str:
        diet = self.profile.get("diet")
        allergens = self.profile.get("allergens") or []
        bits = []
        if diet and diet != "nonveg":
            bits.append(f"fit your {diet} preference")
        if allergens:
            bits.append(f"avoid {', '.join(allergens)}")
        if not bits:
            return ""
        return f" All of these {' and '.join(bits)}."

    # -------------------------------------------------------- no-result handling
    async def _alternatives(self, term_or_category: str | None, filters: Filters) -> tuple[list[dict], str | None]:
        """Related, profile-safe dishes for a missing request (category terms, same filters)."""
        category_key = None
        if term_or_category:
            cat = get_category(term_or_category)
            category_key = cat.key if cat else category_for_dish_word(term_or_category)
        if not category_key:
            return [], None
        cat = get_category(category_key)
        if cat is None:
            return [], None
        args = self._base_args(filters, sort="rating", offset=0, limit=PAGE_SIZE + 1)
        if cat.search_terms:
            args["query_any"] = list(cat.search_terms)
        if cat.cuisine:
            args["cuisine"] = cat.cuisine
        dishes = await self._query_dishes(args, label="Looking for similar options…")
        return dishes[:PAGE_SIZE], cat.label

    async def _no_results(self, intent: IntentResult) -> str:
        """Explain honestly, then proactively offer related options that are still safe."""
        query = intent.dish_query or "that"
        f = intent.filters
        limit_bits = []
        if f.max_price is not None:
            limit_bits.append(f"under {inr(f.max_price)}")
        if f.max_eta_minutes is not None:
            limit_bits.append(f"within {f.max_eta_minutes} minutes")
        if f.min_spice is not None:
            limit_bits.append("spicy")
        if f.cuisine:
            limit_bits.append(f.cuisine)
        extra = f" with {' and '.join(limit_bits)}" if limit_bits else ""

        dishes, label = await self._alternatives(intent.dish_query, f)
        if dishes:
            options = [self._option_from_dish(d) for d in dishes]
            self._remember_search("dish", query=None, filters=f, sort="rating", offset=len(options))
            header = (f"I couldn't find {query.title()}{extra} that matches your diet and allergy profile. "
                      f"These {label} options are available instead:")
            tail = 'Say "add option 1" if one of these works for you.'
            quantity = intent.quantity or 1
            if intent.action == "add_to_cart" or intent.intent == Intent.ORDERING:
                total = options[0]["price"] * quantity
                if total > settings.high_value_threshold:
                    tail = (
                        f'You asked for {quantity} — {quantity} × {options[0]["name"]} would come to '
                        f'{inr(total)}, above {inr(settings.high_value_threshold)}, so I would need your explicit '
                        f'confirmation of that amount before placing it. Say "add option 1" to go ahead.'
                    )
                else:
                    tail = (
                        f'You asked for {quantity} — say "add option 1" and I\'ll put {quantity} × '
                        f'{options[0]["name"]} ({inr(total)}) in the cart and show the preview.'
                    )
            return self._present(options, header, tail=tail)

        self.ctx.pending_clarification = {
            "kind": "relax", "query": intent.dish_query, "filters": intent.filters.model_dump(),
        }
        return (
            f"I couldn't find {query.title()}{extra} that matches your diet and allergy profile. "
            "Would you like me to show similar options instead?"
        )

    async def _blocked_explanation(self, query: str, filters: Filters | None = None) -> str | None:
        """Explain when the requested dish exists but is unsafe for this profile,
        then offer related dishes that ARE safe."""
        tid = await self.trace("Checking your diet and allergen profile…")
        args: dict[str, Any] = {"query": query, "city": self.profile.get("city"), "limit": 12, "include_blocked": True}
        result = await self.tool("search_dishes", args)
        dishes = result.get("dishes", [])
        await self.trace_done(tid, f"{len(dishes)} dish(es) reviewed")
        if not dishes:
            return None
        blocked = [d for d in dishes if not d.get("compatible")]
        if not blocked:
            return None
        reasons: list[str] = []
        for dish in blocked[:3]:
            reasons.extend(dish.get("compatibility_reasons") or [])
        reason = ", ".join(dict.fromkeys(reasons)) or "your diet and allergy profile"
        name = blocked[0]["name"]
        example = f" ({name})" if len(blocked) == 1 else ""
        message = (
            f"I can't offer {query.title()}{example} — it doesn't fit your profile: {reason}. "
            "I haven't added anything to your cart."
        )
        alternatives, label = await self._alternatives(query, filters or Filters())
        if alternatives:
            options = [self._option_from_dish(d) for d in alternatives]
            self._remember_search("dish", query=None, filters=filters or Filters(), sort="rating",
                                  offset=len(options))
            return self._present(
                options,
                f"{message} These {label} options are safe for your profile:",
                tail='Say "add option 1" if one of these works for you.',
            )
        return message + " Would you like me to suggest something similar that's safe for you?"

    async def _mood(self, intent: IntentResult) -> str:
        outcome = intent.desired_outcome
        if not outcome:
            self.ctx.pending_clarification = {"kind": "mood", "mood": intent.mood}
            return (
                "I can help with that. Would you prefer something light and refreshing, or a filling meal? "
                "I'll suggest a few options from the menu that fit your profile."
            )

        preference = MOOD_PREFERENCES.get(outcome, {})
        filters = intent.filters
        if preference.get("max_spice") is not None and filters.max_spice is None:
            filters.max_spice = preference["max_spice"]

        tid = await self.trace("Looking for options that suit that…")
        args: dict[str, Any] = {"city": self.profile.get("city"), "limit": 30}
        args.update(filters.as_search_args())
        result = await self.tool("search_dishes", args)
        dishes = result.get("dishes", [])
        await self.trace_done(tid, f"{len(dishes)} compatible dish(es)")

        if not dishes:
            return "I couldn't find anything suitable with those filters. Want me to widen the search?"

        options = [self._option_from_dish(d) for d in dishes]
        options = self._rank_for_outcome(options, outcome, preference)
        self._set_options(options)
        self.ctx.mood = {"mood": intent.mood, "desired_outcome": outcome}
        self.ctx.pending_clarification = None

        label = OUTCOME_LABELS.get(outcome, "something that suits you")
        header = f"Here are a few options for {label} — picked from what's actually on the menu right now."
        body = self._describe(options, 3)
        note = (
            "These are menu choices based on dish type, spice level and price — I'm not making any nutrition "
            "or health claims. All of them fit your profile."
        )
        return f"{header}\n{body}\n\n{note}\nSay \"add option 1\" if you'd like one of them."

    @staticmethod
    def _rank_for_outcome(options: list[dict], outcome: str, preference: dict) -> list[dict]:
        cuisines = [c.lower() for c in preference.get("cuisines", [])]
        keywords = [k.lower() for k in preference.get("keywords", [])]

        def score(option: dict) -> tuple:
            name = (option.get("name") or "").lower()
            keyword_hit = sum(1 for k in keywords if k in name)
            cuisine_hit = 1 if any(c in name for c in cuisines) else 0
            spice = option.get("spice_level") or 0
            spice_penalty = 0 if spice <= 2 else spice - 2
            return (-keyword_hit, -cuisine_hit, spice_penalty, -(option.get("rating") or 0), option.get("price") or 0)

        return sorted(options, key=score)

    # ---- ordering --------------------------------------------------------------
    async def _resolve_dish(self, query: str, filters: Filters) -> dict:
        """Resolve a dish phrase to ONE dish record, or report ambiguity / no match.

        Order: the options currently on screen (what the user is looking at), then the
        catalogue. A weak match is never accepted - the caller asks instead.
        """
        options = self.ctx.options or []
        if options:
            result = dish_resolver.resolve(query, options, threshold=0.78)
            if result.ok:
                return {"kind": result.kind, "dish": result.best, "options": [result.best]}
            if result.kind == "ambiguous":
                return {"kind": "ambiguous", "dish": None, "options": result.candidates[:4]}

        args = self._base_args(filters, sort="rating", offset=0, limit=25)
        args["query"] = query
        tid = await self.trace("Searching the menu…")
        result = await self.tool("search_dishes", args)
        dishes = [self._option_from_dish(d) for d in result.get("dishes", [])]
        await self.trace_done(tid, f"{len(dishes)} match(es)")
        if dishes:
            scored = dish_resolver.resolve(query, dishes, threshold=0.72)
            if scored.ok:
                return {"kind": scored.kind, "dish": scored.best, "options": [scored.best]}
            if scored.kind == "ambiguous":
                return {"kind": "ambiguous", "dish": None, "options": scored.candidates[:4]}
        return {"kind": "none", "dish": None, "options": []}

    async def _order(self, intent: IntentResult) -> str:
        # 1) an explicit option reference: the exact dish id behind that option
        if intent.option_index:
            options = self.ctx.options or []
            if intent.option_index < 1 or intent.option_index > len(options):
                return f"I only have {len(options)} option(s) in front of me. Which number did you mean?"
            option = options[intent.option_index - 1]
            return await self._add_and_preview(option, intent.quantity or 1)

        self.ctx.last_request = {
            "dish_query": intent.dish_query,
            "category": intent.category,
            "filters": intent.filters.model_dump(),
            "quantity": intent.quantity or 1,
            "at": datetime.now(timezone.utc).isoformat(),
        }

        # 2) a named dish must resolve to THAT dish - never "the first search result"
        if intent.dish_query:
            resolved = await self._resolve_dish(intent.dish_query, intent.filters)
            # the user named a word that matches no dish ("chicken lollipop"): the
            # resolved dish must really contain it, otherwise we ask instead of adding
            unmatched = [n.split(":", 1)[1] for n in (intent.notes or []) if str(n).startswith("unmatched:")]
            if resolved["dish"] and unmatched:
                name = resolved["dish"]["name"].lower()
                if not all(word in name for word in unmatched):
                    resolved = {"kind": "none", "dish": None, "options": []}
            if resolved["kind"] == "none" and unmatched:
                # say the whole phrase the user used ("chicken lollipop"), not just the matched part
                intent = intent.model_copy(
                    update={"dish_query": f"{intent.dish_query} {' '.join(unmatched)}".strip()}
                )
            if resolved["kind"] == "ambiguous":
                choices = resolved["options"][:4]
                self._set_options(choices)
                listing = "; ".join(
                    f"{i + 1}. {o['name']} ({o.get('restaurant_name', '')})" for i, o in enumerate(choices)
                )
                return (
                    f"Which {intent.dish_query.title()} did you mean? I can see: {listing}. "
                    'Say "add option 1" to pick one.'
                )
            if resolved["kind"] == "none":
                blocked = await self._blocked_explanation(intent.dish_query, intent.filters)
                if blocked:
                    return blocked
                return await self._no_results(intent)
            return await self._add_and_preview(resolved["dish"], intent.quantity or 1)

        # 3) a food category ("sweets", "ice cream")
        if intent.category:
            cat = get_category(intent.category)
            if cat is not None:
                dishes = await self._category_dishes(cat, intent.filters, intent.sort or "rating")
                if dishes:
                    options = [self._option_from_dish(d) for d in dishes]
                    self._set_options(options)
                    return await self._add_and_preview(options[0], intent.quantity or 1)

        # 4) filters only ("order something spicy under 300"): the best match is fine
        dishes = await self._search_dishes(intent)
        if not dishes:
            return await self._no_results(intent)
        options = [self._option_from_dish(d) for d in dishes]
        self._set_options(options)
        return await self._add_and_preview(options[0], intent.quantity or 1)

    async def _undo_last(self, intent: IntentResult) -> str:
        """Roll back the last assistant-generated cart change and recover the request."""
        actions = [a for a in (self.ctx.actions or []) if a.get("kind") in ("add", "remove", "update", "clear")]
        if not actions:
            return "I haven't changed your cart yet, so there's nothing to undo. What would you like me to do?"
        last = actions[-1]
        tid = await self.trace("Putting your cart back…")
        try:
            cart = await self._restore_cart(last.get("before") or [])
        except ToolCallFailed as exc:
            await self.trace_done(tid, "could not undo")
            return f"I couldn't undo that: {exc}"
        await self.trace_done(tid, "cart restored")
        await self.emit({"type": "cart", "cart": cart})
        self.ctx.actions = actions[:-1]
        self.ctx.pending_confirmation = None
        if self.ctx.last_added and self.ctx.last_added.get("dish_id") == last.get("dish_id"):
            self.ctx.last_added = None

        what = f"the {last.get('name')}" if last.get("name") else "that"
        lines = [f"Sorry about that — I've taken {what} back out of your cart."]
        request = last.get("request") or self.ctx.last_request or {}
        query = request.get("dish_query")
        if query:
            resolved = await self._resolve_dish(query, Filters(**(request.get("filters") or {})))
            if resolved["kind"] == "ambiguous":
                choices = resolved["options"][:4]
                self._set_options(choices)
                listing = "; ".join(
                    f"{i + 1}. {o['name']} ({o.get('restaurant_name', '')})" for i, o in enumerate(choices)
                )
                lines.append(f"You asked for {query.title()}. Which one did you mean? {listing}")
                return "\n".join(lines)
            if resolved["kind"] == "none":
                blocked = await self._blocked_explanation(query, Filters(**(request.get("filters") or {})))
                if blocked:
                    lines.append(blocked)
                    return "\n".join(lines)
                lines.append(f"I still can't find {query.title()} that fits your profile — would you like similar options?")
                return "\n".join(lines)
            dish = resolved["dish"]
            self._set_options([dish])
            lines.append(
                f"You asked for {query.title()} — I can add {dish['name']} from {dish.get('restaurant_name', '')} "
                f"at {inr(dish['price'])}. Say \"add option 1\" and I'll build the preview."
            )
            return "\n".join(lines)
        lines.append("Your cart is back to how it was before. What would you like to do next?")
        return "\n".join(lines)

    async def _decrement_quantity(self, intent: IntentResult) -> str:
        """Remove N units of one dish (default 1) without deleting the whole line."""
        by = intent.decrement_by or 1
        cart = await self.tool("view_cart", {})
        items = cart.get("items", [])
        if not items:
            return "Your cart is empty, so there's nothing to remove."
        target = None
        if intent.option_index is not None and self.ctx.options:
            if 1 <= intent.option_index <= len(self.ctx.options):
                option = self.ctx.options[intent.option_index - 1]
                target = next((i for i in items if i["dish_id"] == option["dish_id"]), None)
        if target is None and self.ctx.last_added:
            target = next((i for i in items if i["dish_id"] == self.ctx.last_added.get("dish_id")), None)
        if target is None and len(items) == 1:
            target = items[0]
        if target is None:
            names = ", ".join(f"{i['quantity']} × {i['name']}" for i in items)
            return f"Which item should I remove {by} of? Your cart has: {names}."
        if target["quantity"] <= 1:
            return await self._remove_item(
                IntentResult(intent=Intent.CART_MODIFICATION, action="remove_item", reference="last_added")
            )

        before = [{"dish_id": i["dish_id"], "quantity": i["quantity"], "name": i["name"]} for i in items]
        tid = await self.trace("Updating your cart…")
        try:
            cart = await self.tool("decrement_cart_item", {"dish_id": target["dish_id"], "by": by})
        except ToolCallFailed as exc:
            await self.trace_done(tid, "not updated")
            return f"I couldn't update that: {exc}"
        await self.trace_done(tid, f"cart total {inr(cart.get('total'))}")
        await self.emit({"type": "cart", "cart": cart})
        self._push_action("remove", before, cart_snapshot(cart), dish={"dish_id": target["dish_id"], "name": target["name"]})
        self.ctx.pending_confirmation = None
        remaining = next((i for i in cart.get("items", []) if i["dish_id"] == target["dish_id"]), None)
        preview = await self.tool("preview_order", {})
        await self.emit({"type": "preview", "preview": preview})
        self.ctx.pending_confirmation = {
            "confirmation_id": preview["confirmation_id"],
            "total": preview["pricing"]["total"],
            "expires_at": preview["expires_at"],
            "needs_extra_confirmation": preview["needs_extra_confirmation"],
            "awaiting_extra": False,
        }
        if remaining:
            return (
                f"Done — {remaining['quantity']} × {target['name']} left in your cart. New total "
                f"{inr(preview['pricing']['total'])}. Reply \"yes, confirm\" to place it."
            )
        return f"Done — {target['name']} is out of your cart. New total {inr(preview['pricing']['total'])}."

    async def _add_and_preview(self, option: dict, quantity: int, intro: str = "") -> str:
        before_cart = await self.tool("view_cart", {})
        before = cart_snapshot(before_cart)

        tid = await self.trace("Updating your cart…")
        try:
            cart = await self.tool("add_to_cart", {"dish_id": option["dish_id"], "quantity": quantity})
        except ToolCallFailed as exc:
            await self.trace_done(tid, "not added")
            return f"I couldn't add that: {exc}. Nothing has changed in your cart."
        await self.trace_done(tid, f"cart total {inr(cart.get('total'))}")
        await self.emit({"type": "cart", "cart": cart})
        self._push_action("add", before, cart_snapshot(cart), dish=option, note="added to cart")
        self.ctx.last_added = {"dish_id": option["dish_id"], "name": option["name"], "quantity": quantity}
        self.ctx.last_dish = option

        tid = await self.trace("Preparing your order preview…")
        try:
            preview = await self.tool("preview_order", {})
        except ToolCallFailed as exc:
            await self.trace_done(tid, "preview unavailable")
            return f"I added it to your cart, but I couldn't build the preview: {exc}"
        await self.trace_done(tid, f"total {inr(preview['pricing']['total'])}")
        await self.emit({"type": "preview", "preview": preview})
        self.ctx.pending_confirmation = {
            "confirmation_id": preview["confirmation_id"],
            "total": preview["pricing"]["total"],
            "expires_at": preview["expires_at"],
            "needs_extra_confirmation": preview["needs_extra_confirmation"],
            "awaiting_extra": False,
        }
        self.ctx.pending_clarification = None

        restaurant_name = option.get("restaurant_name") or preview["restaurant"]["name"]
        lines: list[str] = []
        if intro:
            lines.append(intro)
        lines.append(f"Added {quantity} × {option['name']} from {restaurant_name}. Here's your preview:")

        groups = preview.get("groups") or []
        if len(groups) > 1:
            for group in groups:
                lines.append(
                    f"\n{group['restaurant']['name']} — subtotal {inr(group['subtotal'])}, about "
                    f"{group['eta_minutes']} min"
                )
                for item in group["items"]:
                    lines.append(f"• {item['quantity']} × {item['name']} — {inr(item['line_total'])}")
            lines.append(
                f"\nTotal {inr(preview['pricing']['total'])} across {len(groups)} restaurants. Each restaurant is a "
                "separate delivery with its own arrival time."
            )
        else:
            for item in preview["items"]:
                lines.append(f"• {item['quantity']} × {item['name']} — {inr(item['line_total'])}")
            lines.append(
                f"Total {inr(preview['pricing']['total'])} (dish prices only) · ETA about "
                f"{preview['delivery']['eta_minutes']} min · delivering to {preview['delivery']['address']}."
            )
        if preview["needs_extra_confirmation"]:
            lines.append(
                f"This total is above {inr(preview['high_value_threshold'])}, so I need one more explicit "
                "confirmation of the amount before I place it."
            )
        lines.append('Reply "yes, confirm" to place the order, or tell me what to change.')
        return "\n".join(lines)

    # ---- confirmation ------------------------------------------------------------
    async def _place_order(self, intent: IntentResult) -> str:
        pending = self.ctx.pending_confirmation or {}
        if not pending.get("confirmation_id"):
            return "There's no order waiting for your confirmation right now. What would you like to do?"
        extra = bool(pending.get("awaiting_extra"))
        tid = await self.trace("Placing your order…")
        try:
            order = await self.tool(
                "place_order",
                {"confirmation_id": pending["confirmation_id"], "extra_confirmation": extra},
            )
        except ToolCallFailed as exc:
            message = str(exc)
            await self.trace_done(tid, "not placed")
            if message.startswith("extra_confirmation_required"):
                pending["awaiting_extra"] = True
                self.ctx.pending_confirmation = pending
                return (
                    f"That order comes to {inr(pending.get('total', 0))}, which is above the "
                    f"{inr(2000)} limit. Please confirm the amount explicitly and I'll place it right away."
                )
            if message.startswith(("confirmation_expired", "cart_changed", "confirmation_used")):
                try:
                    preview = await self.tool("preview_order", {})
                    self.ctx.pending_confirmation = {
                        "confirmation_id": preview["confirmation_id"],
                        "total": preview["pricing"]["total"],
                        "expires_at": preview["expires_at"],
                        "needs_extra_confirmation": preview["needs_extra_confirmation"],
                        "awaiting_extra": False,
                    }
                    await self.emit({"type": "preview", "preview": preview})
                    return (
                        "That preview had expired or your cart changed, so I refreshed it. "
                        f"Total {inr(preview['pricing']['total'])}. Reply \"yes, confirm\" to place it."
                    )
                except ToolCallFailed as inner:
                    return f"I couldn't place the order: {inner}"
            return f"I couldn't place the order: {message}"

        await self.trace_done(tid, f"order #{order['order_id']} placed")
        await self.emit({"type": "order", "order": order})
        self.ctx.pending_confirmation = None
        self.ctx.last_order_id = order["order_id"]
        return (
            f"Done — order #{order['order_id']} is placed at {order['restaurant']['name']} for "
            f"{inr(order['total'])}, arriving in about {order['eta_minutes']} minutes. "
            "Ask me to track it any time."
        )

    async def _reject(self, intent: IntentResult) -> str:
        # keep the cart and the still-valid preview; just do not place anything
        self.ctx.pending_clarification = None
        return (
            "No problem — I won't place that order. Your cart is still saved, so say \"confirm\" whenever "
            "you're ready, or tell me what you'd like to change."
        )

    # ---- cart ---------------------------------------------------------------------
    async def _view_cart(self, intent: IntentResult) -> str:
        cart = await self.tool("view_cart", {})
        await self.emit({"type": "cart", "cart": cart})
        if not cart["items"]:
            return "Your cart is empty. Tell me what you feel like eating and I'll find something."
        lines = [f"Your cart from {cart['restaurant']['name']}:"]
        for item in cart["items"]:
            lines.append(f"• {item['quantity']} × {item['name']} — {inr(item['line_total'])}")
        lines.append(f"Total {inr(cart['total'])} · ETA about {cart['eta_minutes']} min.")
        return "\n".join(lines)

    async def _cart_modification(self, intent: IntentResult) -> str:
        action = intent.action
        if action == "undo_last":
            return await self._undo_last(intent)
        if action == "decrement_quantity":
            return await self._decrement_quantity(intent)
        if action == "clear_cart":
            cart = await self.tool("view_cart", {})
            if not cart["items"]:
                return "Your cart is already empty."
            before = [{"dish_id": i["dish_id"], "quantity": i["quantity"], "name": i["name"]} for i in cart["items"]]
            for item in cart["items"]:
                cart = await self.tool("remove_from_cart", {"dish_id": item["dish_id"]})
            self._push_action("clear", before, [], note="cleared the cart")
            self.ctx.pending_confirmation = None
            self.ctx.last_added = None
            await self.emit({"type": "cart", "cart": cart})
            return "Done — I've emptied your cart. What would you like to explore instead?"
        if action == "update_quantity":
            return await self._update_quantity(intent)
        if action == "replace_item":
            return await self._replace_item(intent)
        return await self._remove_item(intent)

    async def _resolve_cart_target(self, intent: IntentResult) -> tuple[dict | None, str | None]:
        """Return (cart_item, clarifying_question)."""
        cart = await self.tool("view_cart", {})
        items = cart["items"]
        if intent.option_index is not None:
            options = self.ctx.options or []
            if 1 <= intent.option_index <= len(options):
                option = options[intent.option_index - 1]
                match = next((i for i in items if i["dish_id"] == option["dish_id"]), None)
                if match is None:
                    return None, (
                        f"Option {intent.option_index} ({option['name']}) isn't in your cart yet — I haven't added it. "
                        "Do you want me to add it, or were you trying to remove something else?"
                    )
                return match, None
            return None, "I can't see that option any more. Which item in your cart should I remove?"
        if not items:
            return None, "Your cart is empty, so there's nothing to remove. What would you like instead?"
        if intent.reference == "last_added" and self.ctx.last_added:
            match = next((i for i in items if i["dish_id"] == self.ctx.last_added.get("dish_id")), None)
            if match is not None:
                return match, None
        if len(items) == 1:
            return items[0], None
        names = ", ".join(i["name"] for i in items)
        return None, f"Which item should I remove — {names}?"

    async def _remove_item(self, intent: IntentResult) -> str:
        target, question = await self._resolve_cart_target(intent)
        if target is None:
            return question or "Which item would you like me to remove?"
        before_cart = await self.tool("view_cart", {})
        before = cart_snapshot(before_cart)
        tid = await self.trace("Updating your cart…")
        try:
            cart = await self.tool("remove_from_cart", {"dish_id": target["dish_id"]})
        except ToolCallFailed as exc:
            await self.trace_done(tid, "not removed")
            return f"I couldn't remove it: {exc}"
        await self.trace_done(tid, "removed")
        await self.emit({"type": "cart", "cart": cart})
        self._push_action("remove", before, cart_snapshot(cart),
                          dish={"dish_id": target["dish_id"], "name": target["name"]}, note="removed from cart")
        # the old preview can no longer be used: the cart hash changed
        self.ctx.pending_confirmation = None
        if self.ctx.last_added and self.ctx.last_added.get("dish_id") == target["dish_id"]:
            self.ctx.last_added = None
        if not cart["items"]:
            return (
                f"Done — I've removed {target['name']} from your cart. Your cart is now empty. "
                "What would you like to explore instead?"
            )
        remaining = ", ".join(f"{i['quantity']} × {i['name']}" for i in cart["items"])
        return (
            f"Done — I've removed {target['name']} from your cart. You still have {remaining} "
            f"(total {inr(cart['total'])}). Say \"confirm\" if you'd like a fresh preview."
        )

    async def _update_quantity(self, intent: IntentResult) -> str:
        cart = await self.tool("view_cart", {})
        items = cart["items"]
        if not items:
            return "Your cart is empty — tell me which dish you'd like first."
        target = None
        if self.ctx.last_added:
            target = next((i for i in items if i["dish_id"] == self.ctx.last_added.get("dish_id")), None)
        if target is None and len(items) == 1:
            target = items[0]
        if target is None:
            return "Which dish should I change the quantity for?"
        quantity = intent.quantity or 1
        before = cart_snapshot({"items": items})
        tid = await self.trace("Updating your cart…")
        try:
            cart = await self.tool("update_cart_item", {"dish_id": target["dish_id"], "quantity": quantity})
        except ToolCallFailed as exc:
            await self.trace_done(tid, "not updated")
            return f"I couldn't update the quantity: {exc}"
        await self.trace_done(tid, f"cart total {inr(cart.get('total'))}")
        await self.emit({"type": "cart", "cart": cart})
        self._push_action("update", before, cart_snapshot(cart),
                          dish={"dish_id": target["dish_id"], "name": target["name"]}, note="quantity changed")
        self.ctx.last_added = {"dish_id": target["dish_id"], "name": target["name"], "quantity": quantity}
        # the previous confirmation is now stale because the cart changed
        self.ctx.pending_confirmation = None

        preview = await self.tool("preview_order", {})
        await self.emit({"type": "preview", "preview": preview})
        self.ctx.pending_confirmation = {
            "confirmation_id": preview["confirmation_id"],
            "total": preview["pricing"]["total"],
            "expires_at": preview["expires_at"],
            "needs_extra_confirmation": preview["needs_extra_confirmation"],
            "awaiting_extra": False,
        }
        extra = ""
        if preview["needs_extra_confirmation"]:
            extra = (
                f" That's above {inr(preview['high_value_threshold'])}, so I'd need an extra confirmation of the amount."
            )
        return (
            f"Updated — {quantity} × {target['name']}. Your new total is {inr(preview['pricing']['total'])} "
            f"and the preview is refreshed.{extra} Reply \"yes, confirm\" to place it."
        )

    async def _replace_item(self, intent: IntentResult) -> str:
        # an explicit choice from the comparison cards: "replace with option 1"
        if intent.option_index and self.ctx.deals:
            deals = (self.ctx.deals or {}).get("deals", [])
            if 1 <= intent.option_index <= len(deals):
                return await self._apply_replacement(deals[intent.option_index - 1])
        dish_id = None
        if self.ctx.last_added:
            dish_id = self.ctx.last_added.get("dish_id")
        if not dish_id:
            cart = await self.tool("view_cart", {})
            if cart["items"]:
                dish_id = cart["items"][0]["dish_id"]
        if not dish_id:
            return "Which dish should I replace? Show me an option first and I'll compare alternatives."
        return await self._deals(IntentResult(intent=Intent.SMART_DEALS, action="find_better_deals",
                                              reference="last_dish"), dish_id_override=dish_id)

    async def _apply_replacement(self, deal: dict) -> str:
        """Swap the cart for the chosen alternative - only ever on an explicit user choice."""
        cart = await self.tool("view_cart", {})
        tid = await self.trace("Updating your cart…")
        for item in cart.get("items", []):
            cart = await self.tool("remove_from_cart", {"dish_id": item["dish_id"]})
        quantity = deal.get("quantity_in_cart") or 1
        try:
            cart = await self.tool("add_to_cart", {"dish_id": deal["dish"]["dish_id"], "quantity": quantity})
        except ToolCallFailed as exc:
            await self.trace_done(tid, "not replaced")
            return f"I couldn't switch to that: {exc}"
        await self.trace_done(tid, f"cart total {inr(cart.get('total'))}")
        await self.emit({"type": "cart", "cart": cart})
        self.ctx.pending_confirmation = None
        self.ctx.last_added = {"dish_id": deal["dish"]["dish_id"], "name": deal["dish"]["name"], "quantity": quantity}
        self.ctx.last_dish = self._option_from_dish(deal["dish"], deal.get("restaurant"))

        preview = await self.tool("preview_order", {})
        await self.emit({"type": "preview", "preview": preview})
        self.ctx.pending_confirmation = {
            "confirmation_id": preview["confirmation_id"],
            "total": preview["pricing"]["total"],
            "expires_at": preview["expires_at"],
            "needs_extra_confirmation": preview["needs_extra_confirmation"],
            "awaiting_extra": False,
        }
        return (
            f"Switched — {quantity} × {deal['dish']['name']} from {deal['restaurant']['name']} at "
            f"{inr(deal['dish']['price'])} each. New total {inr(preview['pricing']['total'])}. "
            'Reply "yes, confirm" to place it, or tell me what to change.'
        )

    # ---- deals -------------------------------------------------------------------
    async def _deals(self, intent: IntentResult, dish_id_override: str | None = None) -> str:
        dish_id = dish_id_override or (self.ctx.last_dish or {}).get("dish_id") or (
            (self.ctx.last_added or {}).get("dish_id")
        )
        if not dish_id:
            cart = await self.tool("view_cart", {})
            if cart["items"]:
                dish_id = cart["items"][0]["dish_id"]
        if not dish_id:
            return "Which dish should I compare? Show me an option first and I'll look for better value."
        tid = await self.trace("Comparing better-value options…")
        try:
            deals = await self.tool("find_better_deals", {"dish_id": dish_id, "limit": 3,
                                                          "quantity": intent.quantity or 1})
        except ToolCallFailed as exc:
            await self.trace_done(tid, "comparison unavailable")
            return f"I couldn't compare alternatives: {exc}"
        await self.trace_done(tid, f"{deals['deal_count']} alternative(s)")
        await self.emit({"type": "deals", "deals": deals})
        self.ctx.deals = deals

        reference = deals["reference"]["dish"]
        best_price = "best_price" in (intent.notes or [])
        if not deals["deals"]:
            if best_price:
                return (
                    f"Yes — among the matching dishes I found in {self.profile.get('city', 'your city')}, "
                    f"{reference['name']} at {inr(reference['price'])} is the lowest listed price. "
                    "I compared every compatible dish with the same name that is open right now."
                )
            return (
                f"I compared {reference['name']} with everything compatible nearby and couldn't find a cheaper "
                "or better-value alternative right now."
            )
        lines = [f"Compared with {reference['name']} at {inr(reference['price'])}:"]
        for index, deal in enumerate(deals["deals"], start=1):
            saving = deal["price_difference_per_unit"]
            saving_text = f"saving {inr(saving)}" if saving > 0 else "same price, better rated"
            lines.append(
                f"{index}. {deal['kind_label']} — {deal['dish']['name']} at {inr(deal['dish']['price'])} "
                f"({deal['restaurant']['name']}), {saving_text} · ETA {deal['dish']['eta_minutes']} min"
            )
        if best_price:
            cheapest = min(deals["deals"], key=lambda d: d["dish"]["price"])
            lines.append(
                f"So no — {cheapest['dish']['name']} at {inr(cheapest['dish']['price'])} is cheaper by "
                f"{inr(reference['price'] - cheapest['dish']['price'])} (listed price only)."
            )
        lines.append(
            "Comparisons use listed dish prices only, and quantity is compared only where the dish name states "
            "it. I haven't changed your cart — say \"replace with option 1\" if you want one of these."
        )
        return "\n".join(lines)

    # ---- restaurants ---------------------------------------------------------------
    async def _restaurants(self, intent: IntentResult) -> str:
        tid = await self.trace("Looking at restaurants…")
        args: dict[str, Any] = {"city": self.profile.get("city"), "limit": 5}
        args.update(intent.filters.as_search_args())
        try:
            result = await self.tool("search_restaurants", args)
        except ToolCallFailed as exc:
            await self.trace_done(tid, "search failed")
            return f"I couldn't search restaurants: {exc}"
        restaurants = result.get("restaurants", [])
        await self.trace_done(tid, f"{len(restaurants)} restaurant(s)")
        if not restaurants:
            return "I couldn't find a restaurant that fits your profile right now. Want me to widen the search?"
        lines = [f"Restaurants in {self.profile.get('city', 'your city')} that can serve you:"]
        for index, restaurant in enumerate(restaurants[:5], start=1):
            lines.append(
                f"{index}. {restaurant['name']} — {restaurant['cuisine']} · ★ {restaurant['rating']} · "
                f"ETA {restaurant['eta_minutes']} min · {restaurant['compatible_dish_count']} dishes you can eat"
            )
        lines.append('Tell me a restaurant name or "show the menu of option 1" and I\'ll take it from there.')
        return "\n".join(lines)

    async def _restaurant_menu(self, intent: IntentResult) -> str:
        """RESTAURANT_NOT_FOUND vs NO_COMPATIBLE_DISHES vs RESTAURANT_CLOSED are different answers."""
        name = intent.restaurant_name or ""
        tid = await self.trace("Looking for that restaurant…")
        try:
            found = await self.tool("find_restaurant", {"query": name, "city": self.profile.get("city"), "limit": 5})
        except ToolCallFailed as exc:
            await self.trace_done(tid, "lookup failed")
            return f"I couldn't look that restaurant up: {exc}"
        matches = found.get("restaurants", [])
        await self.trace_done(tid, f"{len(matches)} match(es)")

        if not matches:
            return (
                f"RESTAURANT_NOT_FOUND: I couldn't find a restaurant called \"{name.title()}\" in "
                f"{self.profile.get('city', 'your city')}. Could you check the name?"
            )
        # more than one strong, different name -> ask which
        strong = [m for m in matches if m.get("match_score", 0) >= 0.9]
        if len(strong) > 1 and len({m["name"] for m in strong}) > 1:
            listing = "; ".join(f"{i + 1}. {m['name']}" for i, m in enumerate(strong[:4]))
            self._set_options([self._option_from_restaurant(m) for m in strong[:4]])
            return f"I found more than one restaurant that could be it: {listing}. Which one did you mean?"

        restaurant = matches[0]
        menu = await self.tool("get_menu", {"restaurant_id": restaurant["id"]})
        self.ctx.last_restaurant = {"id": restaurant["id"], "name": restaurant["name"]}
        allowed = [d for d in menu["dishes"] if d["compatible"]]
        if intent.filters.veg_only:
            allowed = [d for d in allowed if d["veg_type"] == "veg"]

        if not menu.get("dishes"):
            return f"MENU_NOT_FOUND: {restaurant['name']} has no menu listed right now."
        if not allowed:
            reason = (
                f"it doesn't fit your {self.profile.get('diet')} diet and allergen profile"
                if not intent.filters.veg_only
                else "there are no vegetarian dishes on it"
            )
            return (
                f"I found {restaurant['name']}, but I couldn't find dishes on its menu that match your current "
                f"restrictions ({reason}). It has {len(menu['dishes'])} dishes in total."
            )
        if not restaurant.get("is_open", True):
            return (
                f"RESTAURANT_CLOSED: {restaurant['name']} is currently closed "
                f"(hours {restaurant.get('open_hours', 'n/a')}), so it can't take orders right now."
            )

        allowed.sort(key=lambda d: (-d["rating"], d["price"]))
        options = [self._option_from_dish(d, restaurant) for d in allowed[:4]]
        self._set_options(options)
        self.ctx.pending_clarification = None
        corrected = "" if restaurant["name"].lower() == name.lower() else f" (I matched it to {restaurant['name']})"
        if intent.should_add_to_cart:
            return await self._add_and_preview(options[0], intent.quantity or 1,
                                               intro=f"Here's what {restaurant['name']} does best for your profile{corrected}.")
        filter_note = " vegetarian dishes" if intent.filters.veg_only else " dishes that fit your profile"
        return (
            f"Here's the {restaurant['name']} menu — {len(allowed)} of {len(menu['dishes'])}{filter_note}{corrected}:\n"
            + self._describe(options, len(options))
            + '\nSay "add option 1" and I\'ll build the cart and show a preview.'
        )

    def _option_from_restaurant(self, restaurant: dict) -> dict:
        return {
            "dish_id": None,
            "name": restaurant["name"],
            "restaurant_id": restaurant["id"],
            "restaurant_name": restaurant["name"],
            "price": 0,
            "rating": restaurant.get("rating"),
            "eta_minutes": restaurant.get("eta_minutes"),
        }

    # ---- orders ----------------------------------------------------------------------
    async def _track(self, intent: IntentResult) -> str:
        tid = await self.trace("Checking your order…")
        try:
            if intent.order_id:
                order = await self.tool("track_order", {"order_id": intent.order_id})
            else:
                listing = await self.tool("list_orders", {"limit": 1})
                if not listing.get("orders"):
                    await self.trace_done(tid, "no orders")
                    return "You don't have any orders yet."
                order = listing["orders"][0]
        except ToolCallFailed as exc:
            await self.trace_done(tid, "not found")
            return f"I couldn't find that order: {exc}"
        await self.trace_done(tid, order["status"])
        await self.emit({"type": "order", "order": order})
        eta = order.get("minutes_remaining")
        eta_text = f" — about {eta} minutes to arrival" if eta is not None and order["status"] != "DELIVERED" else ""
        return (
            f"Order #{order['order_id']} from {order['restaurant']['name']} is {order['status'].replace('_', ' ').lower()}"
            f"{eta_text}. Total {inr(order['total'])}."
        )

    async def _cancel(self, intent: IntentResult) -> str:
        tid = await self.trace("Cancelling your order…")
        try:
            if intent.order_id:
                order_id = intent.order_id
            else:
                listing = await self.tool("list_orders", {"limit": 1})
                if not listing.get("orders"):
                    await self.trace_done(tid, "no orders")
                    return "You don't have any orders to cancel yet."
                latest = listing["orders"][0]
                if not latest.get("can_cancel"):
                    await self.trace_done(tid, "not cancellable")
                    return f"Order #{latest['order_id']} is already {latest['status'].lower()}, so it can't be cancelled."
                order_id = latest["order_id"]
            cancelled = await self.tool("cancel_order", {"order_id": order_id, "reason": "Cancelled by the customer"})
        except ToolCallFailed as exc:
            await self.trace_done(tid, "not cancelled")
            return f"I couldn't cancel it: {exc}"
        await self.trace_done(tid, f"order #{order_id} cancelled")
        await self.emit({"type": "order", "order": cancelled})
        return f"Done — order #{order_id} is cancelled."
