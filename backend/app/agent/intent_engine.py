"""Intent understanding for Genie.

Two interpreters produce the *same* validated `IntentResult`:

  * `deterministic_interpret(...)` - rule + lexicon based, always available.
  * `interpret_with_sarvam(...)`   - asks sarvam-105b for structured JSON and
    validates it with Pydantic; any failure falls back to the deterministic one.

The executor (agent/executor.py) only ever sees an `IntentResult`, so both modes
share the intent schema, the business rules, the safety engine and the MCP tools.
The model never touches the database: it chooses an intent and the executor
decides which MCP tools to call.
"""
from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator

from .food_categories import detect_category


# --------------------------------------------------------------------------- intents

class Intent(str, Enum):
    GREETING = "GREETING"
    FOOD_RECOMMENDATION = "FOOD_RECOMMENDATION"
    MOOD_BASED_RECOMMENDATION = "MOOD_BASED_RECOMMENDATION"
    DISH_SEARCH = "DISH_SEARCH"
    FOOD_CATEGORY_SEARCH = "FOOD_CATEGORY_SEARCH"
    MENU_EXPLORATION = "MENU_EXPLORATION"
    RESTAURANT_SEARCH = "RESTAURANT_SEARCH"
    ATTRIBUTE_FILTER_SEARCH = "ATTRIBUTE_FILTER_SEARCH"
    SMART_DEALS = "SMART_DEALS"
    COMPARISON = "COMPARISON"
    ORDERING = "ORDERING"
    CART_VIEW = "CART_VIEW"
    CART_MODIFICATION = "CART_MODIFICATION"
    ORDER_CONFIRMATION = "ORDER_CONFIRMATION"
    ORDER_REJECTION = "ORDER_REJECTION"
    ORDER_TRACKING = "ORDER_TRACKING"
    ORDER_CANCELLATION = "ORDER_CANCELLATION"
    CLARIFICATION = "CLARIFICATION"
    GENERAL_QUESTION = "GENERAL_QUESTION"


class Filters(BaseModel):
    min_spice: int | None = Field(default=None, ge=0, le=5)
    max_spice: int | None = Field(default=None, ge=0, le=5)
    max_price: float | None = Field(default=None, gt=0)
    min_rating: float | None = Field(default=None, ge=0, le=5)
    max_eta_minutes: int | None = Field(default=None, gt=0)
    cuisine: str | None = None
    veg_only: bool = False
    jain_only: bool = False
    max_price_band: int | None = Field(default=None, ge=1, le=4)

    def is_empty(self) -> bool:
        return not any(
            [self.min_spice is not None, self.max_spice is not None, self.max_price is not None,
             self.min_rating is not None, self.max_eta_minutes is not None, self.cuisine,
             self.veg_only, self.jain_only, self.max_price_band is not None]
        )

    def as_search_args(self) -> dict[str, Any]:
        args: dict[str, Any] = {}
        if self.min_spice is not None:
            args["min_spice"] = self.min_spice
        if self.max_spice is not None:
            args["max_spice"] = self.max_spice
        if self.max_price is not None:
            args["max_price"] = self.max_price
        if self.min_rating is not None:
            args["min_rating"] = self.min_rating
        if self.max_eta_minutes is not None:
            args["max_eta_minutes"] = self.max_eta_minutes
        if self.cuisine:
            args["cuisine"] = self.cuisine
        if self.veg_only:
            args["veg_only"] = True
        if self.jain_only:
            args["jain_only"] = True
        if self.max_price_band is not None:
            args["max_price_band"] = self.max_price_band
        return args


class IntentResult(BaseModel):
    intent: Intent
    action: str
    dish_query: str | None = None
    category: str | None = None          # FOOD_CATEGORY_SEARCH: ICE_CREAM, DESSERTS, SNACKS ...
    sort: str | None = None              # rating | price | spice | eta
    offset: int | None = Field(default=None, ge=0)
    refine_previous: bool = False        # a filter-only message that narrows the previous search
    filters: Filters = Field(default_factory=Filters)
    quantity: int | None = Field(default=None, ge=1, le=20)
    decrement_by: int | None = Field(default=None, ge=1, le=20)
    undo: bool = False                   # reject the last assistant cart action and roll it back
    option_index: int | None = Field(default=None, ge=1, le=20)
    reference: str | None = None  # last_dish | last_added | option | cart | previous_search | order
    mood: str | None = None
    desired_outcome: str | None = None
    restaurant_name: str | None = None
    order_id: int | None = None
    should_add_to_cart: bool = False
    should_place_order: bool = False
    needs_clarification: bool = False
    clarification_question: str | None = None
    scope: str | None = None
    confidence: float = 1.0
    source: str = "deterministic"
    notes: list[str] = Field(default_factory=list)

    @field_validator("action")
    @classmethod
    def _action_ok(cls, v: str) -> str:
        return v or "show_options"


class ConversationContext(BaseModel):
    """What Genie remembers between turns (persisted in conversations.state)."""

    options: list[dict[str, Any]] = Field(default_factory=list)
    last_dish: dict[str, Any] | None = None
    last_added: dict[str, Any] | None = None
    last_filters: dict[str, Any] = Field(default_factory=dict)
    last_search: dict[str, Any] | None = None
    last_intent: str | None = None
    last_scope: str | None = None
    pending_confirmation: dict[str, Any] | None = None
    pending_clarification: dict[str, Any] | None = None
    cart_items: list[dict[str, Any]] = Field(default_factory=list)
    last_restaurant: dict[str, Any] | None = None   # restaurant whose menu was last shown
    actions: list[dict[str, Any]] = Field(default_factory=list)  # assistant cart actions (undoable)
    last_request: dict[str, Any] | None = None      # the dish request that started the last ordering turn
    last_order_id: int | None = None
    mood: dict[str, Any] | None = None
    deals: dict[str, Any] | None = None

    @classmethod
    def from_state(cls, state: dict[str, Any] | None) -> "ConversationContext":
        state = state or {}
        known = {k: state[k] for k in cls.model_fields if k in state}
        try:
            return cls(**known)
        except Exception:
            return cls()

    def to_state(self, base: dict[str, Any] | None = None) -> dict[str, Any]:
        merged = dict(base or {})
        merged.update(self.model_dump())
        return merged


# -------------------------------------------------------------------------- lexicon

FILLER_WORDS = {
    "a", "an", "the", "and", "or", "of", "in", "on", "at", "to", "for", "with", "from", "by",
    "is", "are", "am", "was", "were", "be", "been", "do", "does", "did", "have", "has", "had",
    "i", "me", "my", "we", "us", "you", "your", "it", "its", "this", "that", "these", "those",
    "what", "whats", "wha", "wat", "which", "who", "where", "when", "how", "why", "whos",
    "show", "tell", "give", "list", "find", "get", "want", "wants", "wanted", "would", "like",
    "need", "please", "pls", "plz", "can", "could", "may", "will", "should", "there", "here",
    "any", "some", "something", "anything", "everything", "all", "available", "avail", "option",
    "options", "item", "items", "thing", "things", "dish", "dishes", "food", "foods", "meal",
    "meals", "eat", "eating", "now", "today", "tonight", "right", "ok", "okay", "just", "also",
    "so", "then", "about", "around", "under", "below", "less", "than", "more", "most", "much",
    "very", "really", "quite", "too", "not", "no", "yes", "yeah", "yep", "nope", "sure", "fine",
    "but", "if", "as", "up", "out", "off", "over", "again", "still", "only", "own", "same",
    "other", "another", "else", "such", "best", "good", "great", "nice", "cheap", "cheaper",
    "cheapest", "expensive", "value", "kind", "sort", "type", "kind", "time", "minute", "minutes",
    "mins", "min", "rs", "inr", "rupee", "rupees", "budget", "price", "prices", "rating", "rated",
    "star", "stars", "arrive", "arrives", "arriving", "delivery", "deliver", "menu", "menus",
    "eat", "hungry", "craving", "mood", "feel", "feeling", "look", "looking", "see", "seeing",
    "help", "thanks", "thank", "hi", "hello", "hey", "namaste", "genie", "please",
    "spicy", "spice", "spices", "mild", "milder", "medium", "hot", "bland", "fiery", "strong",
    "add", "adds", "adding", "cart", "basket", "order", "orders", "put", "take", "remove",
    "delete", "clear", "empty", "make", "set", "change", "update", "show", "see", "view",
    "vegetarian", "veg", "vegan", "jain", "nonveg", "eggetarian", "diet", "allergy", "allergic",
    "peanut", "peanuts", "dairy", "gluten", "soy", "shellfish", "tree", "nuts",
    "available", "options", "items", "list", "thing", "things", "menu", "full", "entire", "whole",
}

MEAL_WORDS = {
    "lunch": "lunch", "dinner": "dinner", "breakfast": "breakfast", "snack": "snacks",
    "snacks": "snacks", "brunch": "brunch",
}

MOOD_WORDS = {
    "tired": "tired", "sleepy": "tired", "exhausted": "tired", "drained": "tired",
    "low energy": "tired", "no energy": "tired", "lethargic": "tired", "fatigue": "tired",
    "stressed": "stressed", "stress": "stressed", "anxious": "stressed", "worried": "stressed",
    "sad": "sad", "down": "sad", "upset": "sad", "bored": "bored", "happy": "happy",
    "celebrating": "celebrating", "celebration": "celebrating", "party": "celebrating",
    "sick": "unwell", "unwell": "unwell", "fever": "unwell", "cold": "unwell",
    "hangover": "hangover", "hungover": "hangover", "humid": "hot weather",
    "rainy": "rainy", "cold weather": "cold", "chilly": "cold",
}

OUTCOME_WORDS = {
    "refreshing": "refreshing", "refresh": "refreshing", "fresh": "refreshing",
    "energetic": "energizing", "energizing": "energizing", "energy": "energizing",
    "active": "energizing", "alert": "energizing", "boost": "energizing",
    "light": "light", "lighter": "light", "healthy": "healthy", "filling": "filling",
    "heavy": "filling", "comfort": "comfort", "comforting": "comfort", "warm": "warm",
    "cooling": "cooling", "cool": "cooling", "sweet": "sweet", "sweetish": "sweet",
    "protein": "protein", "quick": "quick", "fast": "quick",
}

CUISINE_WORDS = {
    "chinese": "Chinese", "south indian": "South Indian", "north indian": "North Indian",
    "street food": "Street Food", "healthy": "Healthy", "seafood": "Seafood",
}

# Spice wording -> dataset spice_level (0-5). The dataset scale is the only source.
SPICE_PHRASES: list[tuple[str, dict[str, int | None]]] = [
    (r"\b(very|extra|really|super|extremely|max(?:imum)?)\s+spicy\b|\bfiery\b|\bspiciest\b", {"min_spice": 5}),
    (r"\bmoderately\s+spicy\b|\bmedium\s+spicy\b|\bmedium\b|\bmoderate(?:ly)?\b", {"min_spice": 3, "max_spice": 3}),
    (r"\bmild(?:ly)?\b|\blightly\s+spicy\b", {"max_spice": 2}),
    (r"\bleast\s+spicy\b|\bnot\s+spicy\b|\bno\s+spice\b|\bnon[- ]?spicy\b|\bbland\b", {"max_spice": 1}),
    (r"\bspicy\b|\bhot\b", {"min_spice": 4}),
]

ORDER_VERBS = r"\b(order|order me|get me|i want|i'd like|i would like|give me|send me|add+|buy|bring me|i'll have|ill have|i will have|put)\b"

# "remove 1 from it" is a decrement, not a full removal
DECREMENT_PATTERNS = [
    r"\b(remove|take off|take out|drop|delete)\s+(one|1|a single)\b",
    r"\b(one|1)\s+less\b",
    r"\bminus\s+(one|1)\b",
    r"\b(decrease|reduce|lower)\s+(by\s+)?(one|1)\b",
    r"\bremove\s+(one|1)\s+(from|off)\b",
]

# rejection of the previous assistant action (not a plain "no")
UNDO_PATTERNS = [
    r"\bnot what i (asked|ordered|wanted|requested|meant)\b",
    r"\bthat'?s not what i\b",
    r"\bthat'?s not right\b",
    r"\bi (didn'?t|did not) ask for\b",
    r"\bwrong (item|dish|thing)\b",
    r"\bnot what i meant\b",
    r"\bundo (that|it|the last)\b",
]

# "is it the best price you got?" -> compare against the current selection
BEST_PRICE_PATTERNS = [
    r"\b(best|better|cheapest|lowest)\s+price\b",
    r"\bis (it|that|this) (a )?(good|fair|best) (price|deal)\b",
    r"\bprice check\b",
    r"\bis that the best\b",
    r"\bworth it\b",
    r"\bgood deal\b",
]

RESTAURANT_NAME_PATTERNS = [
    r"\b(?:menu|food|dishes)\s+(?:in|of|at|from|for)\s+(.+?)\s*$",
    r"\brestaurant\s+name\s+(?:is\s+)?(.+?)\s*$",
    r"\b(?:it'?s|it is|its)\s+(?:the\s+)?(?:restaurant\s+)?(?:name\s+)?(.+?)\s*$",
    r"^\s*(.+?)\s+(?:menu|restaurant)\s*$",
]

# the word "hot" alone is ambiguous (spicy vs served hot)
SPICY_WORDS = re.compile(r"\b(spicy|spice|chilli|chili|chillies|masala|pepper)\b")
SERVED_HOT_WORDS = re.compile(r"\b(served|serve|warm|temperature|heated|steaming|piping)\b")

INCOMPLETE_PATTERNS = [
    r"^\s*list\s+(all\s+)?(things?|items?|dishes?)\s+(in|for|of|at|from|on)?\s*\.*\s*$",
    r"^\s*(show|tell|list)\s+me\s*(the)?\s*(all)?\s*(things?|items?|dishes?)?\s*(in|for|of|at|from|on)?\s*\.*\s*$",
    r"\b(in|for|of|at|from|with|and|or|the)\s*\.{0,3}\s*$",
]

VAGUE_PATTERNS = [
    r"^\s*(something|anything|whatever|surprise me|anything is fine|anything will do)\b",
    r"^\s*(something|anything)\s+(nice|good|great|fine|tasty|decent)\b",
    r"^\s*(food|eat|suggest|recommend|help me)\s*[.!]?\s*$",
    r"^\s*i('m| am)?\s*(hungry|bored)\s*[.!]?\s*$",
]

GREETING_PATTERNS = [r"^\s*(hi|hello|hey|namaste|yo|hola)\b[^a-z]*$", r"^\s*good\s+(morning|afternoon|evening)\b"]

GENERAL_QUESTION_PATTERNS = [
    r"\bwhat can you do\b", r"\bhow do(es)? (you|this) work\b", r"\bwho are you\b",
    r"\bwhat are you\b", r"\bhelp\b\s*$", r"\bhow (do|can) i (use|order)\b",
]

CART_VIEW_PATTERNS = [
    r"\b(my|the|current|view|show|see|open|what'?s? in( my)?)\s*cart\b", r"\bcart\b.*\b(items|contents|total|summary)\b",
]

REMOVE_PATTERNS = [
    r"\b(remove|delete|take out|take off|drop|clear|empty|get rid of)\b",
]

CONFIRM_PATTERNS = [
    r"^\s*(yes|yeah|yep|yup|ok|okay|sure|confirm|confirmed|go ahead|place it|place the order|place my order|order it|do it|proceed|book it|looks good|perfect|correct)\b",
    r"\b(confirm|place) (the |my )?order\b", r"^\s*yes[,!.\s]+confirm\b",
]

REJECT_PATTERNS = [
    r"^\s*(no|nope|nah|not now|no thanks|no thank you|cancel that|don'?t|do not|stop|wait)\b[^a-z]*$",
    r"^\s*(no|nope|nah)\b[,.!\s]+(don'?t|do not|not|stop|wait|thanks|thank you)\b",
]

TRACK_PATTERNS = [r"\b(where is|where'?s|track|status|tracking|arriving|how long)\b.*\border\b", r"^\s*track\b", r"\border status\b"]

CANCEL_PATTERNS = [r"\bcancel\b.*\border\b", r"\border\b.*\bcancel\b", r"\bcancel (my|the|last|previous)\b"]

DEALS_PATTERNS = [
    # comparative wording only - the superlative "cheapest" is a SORT request, not a comparison
    r"\b(cheaper|better deal|better deals|better value|best value|alternatives?|other options?|similar options?|similar but cheaper|anything better|more for the same price|more value|save money|less expensive|cheaper option)\b",
]

COMPARE_PATTERNS = [r"\b(compare|comparison|versus|vs\.?|which one is better|which is better)\b"]

MENU_PATTERNS = [
    r"\b(entire|whole|full|all of the|everything on the|complete)\s+(menu|menu items|catalog|list)\b",
    r"\b(across|in|on|from)\s+(the\s+)?(entire|whole|full)?\s*menu\b",
    r"\bwhat\b.*\b(on|in)\s+(the\s+)?menu\b",
    r"\bwhat (do you|can you) (have|offer|serve)\b",
    r"\bwhat can i (eat|order|get)\b",
    r"\bwhat('?s| is) (available|there)\b",
    r"\b(list|show)\s+(me\s+)?(all|every)\b.*\b(dishes|items|food|options|menu)\b",
    r"\beverything\b",
]

RESTAURANT_SEARCH_PATTERNS = [
    # explicit restaurant questions only - "across all restaurants" is a scope phrase for a
    # dish search, so a bare mention of the word "restaurant" must not route here.
    r"\bwhich restaurants?\b", r"\bwhat restaurants?\b",
    r"\brestaurants?\s+(serve|have|offer|near|around|in|open)\b",
    r"\bnear me\b", r"\bnearby\b", r"\bplaces? to eat\b",
    r"\bwhere can i (get|eat|order)\b", r"\bbest (place|restaurant|cafe)\b",
    r"\bany restaurants?\b", r"\brestaurant list\b", r"\blist.*restaurants?\b",
]

# dish-level wording that wins over a restaurant mention ("dishes across all restaurants")
DISH_LEVEL_PATTERNS = [
    r"\bdishes\b", r"\bdish\b", r"\bitems?\b", r"\bfood items?\b", r"\boptions?\b",
    r"\bwhat can i eat\b", r"\bwhat('?s| is) available\b",
]

SORT_PATTERNS: list[tuple[str, str]] = [
    (r"\b(cheapest|cheap first|cheapest first|lowest price|lowest priced|sort by price|price low to high)\b", "price"),
    (r"\b(highest rated|top rated|best rated|best rating|highest rating|sort by rating|best reviewed)\b", "rating"),
    (r"\b(spiciest|hottest|most spicy|sort by spice)\b", "spice"),
    (r"\b(fastest|quickest|nearest|closest|fastest delivery|quickest delivery)\b", "eta"),
]

SHOW_MORE_PATTERNS = [
    r"^\s*(show|see|give)?\s*me?\s*more\b", r"\bshow more\b", r"\bmore options\b",
    r"\bmore please\b", r"\bmore results\b", r"\bnext page\b", r"\bsee more\b",
    r"\bmore of (these|those|them)\b", r"\bwhat else\b",
]

OTHER_RESTAURANT_PATTERNS = [
    r"\b(another|other|different|some other)\s+restaurants?\b", r"\bfrom another place\b",
]

INCOMPLETE_HINTS = re.compile(r"\b(in|for|of|at|from|with|and|or|the)\s*[.?!]*\s*$")


@dataclass
class Lexicon:
    dish_tokens: set[str] = field(default_factory=set)
    dish_phrases: list[str] = field(default_factory=list)
    dish_bases: list[str] = field(default_factory=list)          # "egg fried rice" (no variant suffix)
    restaurant_names: list[str] = field(default_factory=list)
    cuisines: set[str] = field(default_factory=set)
    known_restaurant_tokens: set[str] = field(default_factory=set)
    restaurant_cities: dict[str, str] = field(default_factory=dict)

    def correct(self, token: str, cutoff: float = 0.82) -> str | None:
        """Map a token to a known dish-name word, tolerating typos / ASR noise."""
        if token in self.dish_tokens:
            return token
        if len(token) < 4:
            return None
        matches = difflib.get_close_matches(token, self.dish_tokens, n=1, cutoff=cutoff)
        return matches[0] if matches else None

    def correct_phrase(self, text: str, cutoff: float = 0.84) -> str | None:
        """Map a run-together / misspelled dish phrase to a real dish base name.

        "fridrice" -> "fried rice"; "eggfridrice" -> "egg fried rice".
        """
        compact = re.sub(r"[^a-z]", "", (text or "").lower())
        if len(compact) < 4:
            return None
        best: tuple[float, str] | None = None
        for base in self.dish_bases:
            base_compact = re.sub(r"[^a-z]", "", base)
            if not base_compact:
                continue
            ratio = difflib.SequenceMatcher(None, compact, base_compact).ratio()
            if ratio >= cutoff and (best is None or ratio > best[0] or (ratio == best[0] and len(base) > len(best[1]))):
                best = (ratio, base)
        return best[1] if best else None

    def find_restaurant(self, text: str) -> str | None:
        low = text.lower()
        for name in self.restaurant_names:
            if name.lower() in low:
                return name
        return None

    def find_restaurant_fuzzy(self, text: str, cutoff: float = 0.78, city: str | None = None) -> tuple[str | None, list[str]]:
        """Resolve a restaurant name that may be misspelled ("dragun hub" -> "Dragon Hub 67").

        Returns (best_name, other_close_names). Exact substring matches win first.
        """
        exact = self.find_restaurant(text)
        if exact:
            return exact, []
        low = (text or "").lower()
        words = [w for w in re.findall(r"[a-z0-9]+", low) if len(w) > 2]
        if not words:
            return None, []
        scored: list[tuple[float, str]] = []
        for name in self.restaurant_names:
            name_low = name.lower()
            name_words = re.findall(r"[a-z0-9]+", name_low)
            # score on the name without its trailing number ("dragon hub" vs "dragon hub 67")
            stem = " ".join(w for w in name_words if not w.isdigit()) or name_low
            phrase = " ".join(words)
            ratio = difflib.SequenceMatcher(None, phrase, stem).ratio()
            if len(words) > 4:  # long sentence: compare the best-matching window instead
                ratio = max(
                    difflib.SequenceMatcher(None, " ".join(words[i:i + 4]), stem).ratio()
                    for i in range(0, len(words) - 3)
                )
            covered = sum(1 for w in words if w in name_words) / max(1, len(words))
            score = max(ratio, covered * 0.95)
            if score >= cutoff:
                scored.append((score, name))
        if not scored:
            return None, []
        # prefer a restaurant in the user's city when names tie
        scored.sort(
            key=lambda pair: (
                -pair[0],
                0 if (city and (self.restaurant_cities.get(pair[1], "").lower() == city.lower())) else 1,
            )
        )
        best_score, best_name = scored[0]
        rivals = [n for sc, n in scored[1:4] if sc >= cutoff and (best_score - sc) < 0.05]
        return best_name, rivals


_LEXICON_CACHE: dict[str, Any] = {}


def get_lexicon(db) -> Lexicon:
    """Dish-name vocabulary used for typo-tolerant, filler-tolerant query cleaning."""
    from ..models import Dish, Restaurant

    key = f"{db.get_bind().url}"
    cached = _LEXICON_CACHE.get(key)
    dish_count = db.query(Dish).count()
    if cached and cached[0] == dish_count:
        return cached[1]

    tokens: set[str] = set()
    phrases: set[str] = set()
    bases: set[str] = set()
    for (name,) in db.query(Dish.name).all():
        low = (name or "").lower()
        words = [w for w in re.findall(r"[a-z]+", low) if len(w) > 2 and w not in {"the", "and"}]
        tokens.update(words)
        if len(words) >= 2:
            phrases.add(" ".join(words[:3]))
        base = " ".join(words)
        if base:
            bases.add(base)
            parts = base.split()
            for i in range(len(parts) - 1):
                bases.add(" ".join(parts[i:i + 2]))
    restaurant_names = [r for (r,) in db.query(Restaurant.name).all()]
    restaurant_cities = {name: city for (name, city) in db.query(Restaurant.name, Restaurant.city).all()}
    cuisines = {c for (c,) in db.query(Restaurant.cuisine).distinct().all()}
    lex = Lexicon(
        dish_tokens=tokens,
        dish_phrases=sorted(phrases, key=len, reverse=True),
        dish_bases=sorted(bases, key=len),
        restaurant_names=restaurant_names,
        cuisines=cuisines,
        known_restaurant_tokens={w for n in restaurant_names for w in re.findall(r"[a-z]+", n.lower())},
        restaurant_cities=restaurant_cities,
    )
    _LEXICON_CACHE[key] = (dish_count, lex)
    return lex


# ------------------------------------------------------------------- deterministic

def _normalise(text: str) -> str:
    t = (text or "").lower().strip()
    t = t.replace("’", "'").replace("₹", " rs ").replace("—", " ").replace("–", " ")
    t = re.sub(r"[^a-z0-9₹'.\s]", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def _blank(work: str, start: int, end: int) -> str:
    return work[:start] + " " + work[end:]


def _extract_filters(work: str, profile: dict) -> tuple[Filters, str, list[str]]:
    """Pull structured constraints out of the sentence and blank them out."""
    filters = Filters()
    notes: list[str] = []

    # delivery time limit
    m = re.search(r"\b(?:within|in|under|by|less than|max(?:imum)?|arrives? in)\s+(\d{1,3})\s*(?:min|mins|minutes)\b", work)
    if m:
        filters.max_eta_minutes = int(m.group(1))
        work = _blank(work, m.start(), m.end())
    m = re.search(r"\barrives?\s+in\s+(\d{1,3})\b", work)
    if m and filters.max_eta_minutes is None:
        filters.max_eta_minutes = int(m.group(1))
        work = _blank(work, m.start(), m.end())

    # budget: "under 300", "below rs 300", "budget 300", "max 300", "300 rupees"
    m = re.search(r"(?:under|below|less than|max(?:imum)?|upto|up to|within|budget(?:\s+of)?|rs\.?|inr)\s*(?:rs\.?|inr)?\s*(\d{2,5})(?!\s*(?:min|mins|minutes))", work)
    if m:
        filters.max_price = float(m.group(1))
        work = _blank(work, m.start(), m.end())
    if filters.max_price is None:
        m = re.search(r"\b(\d{2,5})\s*(?:rs|rupees?|inr)\b", work)
        if m:
            filters.max_price = float(m.group(1))
            work = _blank(work, m.start(), m.end())

    # rating
    m = re.search(r"\b(?:rating|rated|stars?)\s*(?:above|over|at least|of|>)?\s*(\d(?:\.\d)?)\b", work)
    if m:
        filters.min_rating = float(m.group(1))
        work = _blank(work, m.start(), m.end())

    # spice
    for pattern, spec in SPICE_PHRASES:
        m = re.search(pattern, work)
        if m:
            if spec.get("min_spice") is not None and filters.min_spice is None:
                filters.min_spice = spec["min_spice"]
            if spec.get("max_spice") is not None and filters.max_spice is None:
                filters.max_spice = spec["max_spice"]
            work = _blank(work, m.start(), m.end())
            break

    # cuisine
    for phrase, cuisine in CUISINE_WORDS.items():
        m = re.search(rf"\b{re.escape(phrase)}\b", work)
        if m:
            filters.cuisine = cuisine
            work = _blank(work, m.start(), m.end())

    # diet wording (never relaxes the profile - it only narrows)
    if re.search(r"\b(vegetarian|veg only|pure veg|only veg|veg options?|i am veg)\b", work):
        filters.veg_only = True
        work = re.sub(r"\b(vegetarian|veg only|pure veg|only veg|veg options?|i am veg)\b", " ", work)
    if re.search(r"\bjain\b", work):
        filters.jain_only = True
        work = re.sub(r"\bjain\b", " ", work)

    # allergen mentions are handled by the profile; blank them so they are not
    # mistaken for a dish query ("no peanuts", "allergic to soy", "gluten free")
    work = re.sub(r"\b(?:no|without|avoid|free of|free from|allergic to|allergy to|allergic)\s+(?:any\s+)?[a-z]+(?:\s+[a-z]+)?\b", " ", work)
    work = re.sub(r"\b[a-z]+[- ]free\b", " ", work)

    # quantity words that are not a dish query
    work = re.sub(r"\bfor\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\b", " ", work)

    return filters, work, notes


def _extract_quantity(work: str) -> tuple[int | None, str]:
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
             "eight": 8, "nine": 9, "ten": 10, "a couple": 2, "couple": 2, "dozen": 12}
    m = re.search(r"\b(?:make it|make that|make them|change (?:it|that|them) to|set (?:it|that) to|quantity(?: to)?|i want|give me)\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\b", work)
    if m:
        token = m.group(1)
        return (int(token) if token.isdigit() else words.get(token)), _blank(work, m.start(), m.end())
    m = re.search(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s+(?:of\s+)?(?:these|those|them|this|that|it)\b", work)
    if m:
        token = m.group(1)
        return (int(token) if token.isdigit() else words.get(token)), _blank(work, m.start(), m.end())
    m = re.search(r"\b(\d{1,2})\s*x\s+[a-z]", work)
    if m:
        return int(m.group(1)), _blank(work, m.start(), m.end())
    # "10 paneer biryanis": take the number, keep the dish words for the query
    m = re.search(
        r"\b(\d{1,2})\s*(?:x\s+)?(?=[a-z ]{0,30}?\b(?:biryani|biryanis|paneer|dosa|dosas|idli|idlis|curry|curries|"
        r"rice|noodles|thali|salad|chaat|burger|pizza|roti|naan|sandwich|roll|soup|dessert|desserts|dish|dishes|"
        r"plates?|portions?|chikki|options?)\b)",
        work,
    )
    if m and 1 <= int(m.group(1)) <= 20:
        return int(m.group(1)), _blank(work, m.start(), m.end())
    m = re.search(r"\bfor\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\b", work)
    if m:
        token = m.group(1)
        value = int(token) if token.isdigit() else words.get(token)
        if value and 1 <= value <= 20:
            return value, _blank(work, m.start(), m.end())
    m = re.search(r"\border\s+(\d{1,2})\b", work)
    if m and 1 <= int(m.group(1)) <= 20:
        return int(m.group(1)), _blank(work, m.start(), m.end())
    return None, work


def _extract_option_index(work: str) -> tuple[int | None, str]:
    ordinals = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3,
                "fourth": 4, "4th": 4, "fifth": 5, "5th": 5}
    m = re.search(r"^\s*(\d{1,2})\s*\.?\s*$", work)
    if m:
        return int(m.group(1)), _blank(work, m.start(), m.end())
    m = re.search(r"\boption\s*(?:number\s*)?(\d)\b|\bnumber\s*(\d)\b|\b(\d)(?:st|nd|rd|th)\s+(?:one|option|dish|item)\b", work)
    if m:
        return int(next(g for g in m.groups() if g)), _blank(work, m.start(), m.end())
    for word, num in ordinals.items():
        m = re.search(rf"\b{word}\s+(?:one|option|dish|item|result)\b", work)
        if m:
            return num, _blank(work, m.start(), m.end())
    return None, work


def _is_filler(token: str, lex: "Lexicon | None" = None) -> bool:
    """A stop word - tolerating typos such as "addd". Real dish words are never filler."""
    if token in FILLER_WORDS or token in MEAL_WORDS or token in MOOD_WORDS or token in OUTCOME_WORDS:
        return True
    if lex is not None and (token in lex.dish_tokens or token in lex.cuisines or token in lex.known_restaurant_tokens):
        return False
    if len(token) >= 4:
        return bool(difflib.get_close_matches(token, FILLER_WORDS, n=1, cutoff=0.80))
    return False


_UNMATCHED: list[str] = []


def _extract_dish_query(work: str, lex: Lexicon, profile: dict) -> str | None:
    """Filler-tolerant, typo-tolerant dish query built from the lexicon.

    Any word that matched nothing is recorded in `_UNMATCHED` so the caller can
    insist on a dish whose name really contains it ("chicken lollipop" must not
    silently become "chicken").
    """
    _UNMATCHED.clear()
    tokens = re.findall(r"[a-z]+", work)
    kept: list[str] = []
    leftover: list[str] = []
    for token in tokens:
        if _is_filler(token, lex):
            continue
        if token in lex.dish_tokens or token in lex.cuisines or token in lex.known_restaurant_tokens:
            kept.append(token)
            continue
        corrected = lex.correct(token)
        if corrected:
            kept.append(corrected)
        else:
            leftover.append(token)

    if leftover:
        # run-together / misspelled phrase: "fridrice" -> "fried rice",
        # "egg fridrice" -> "egg fried rice"
        phrase = lex.correct_phrase(" ".join(leftover))
        if phrase:
            prefix = [t for t in kept if t not in phrase.split()]
            return " ".join(prefix + phrase.split())[:60]
        _UNMATCHED.extend(leftover)
    if not kept:
        return None
    # de-duplicate while preserving order
    seen: list[str] = []
    for token in kept:
        if token not in seen:
            seen.append(token)
    return " ".join(seen[:4])


def _detect_mood(work: str) -> tuple[str | None, str | None]:
    mood = None
    outcome = None
    for phrase, value in sorted(MOOD_WORDS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(phrase)}\b", work):
            mood = value
            break
    for phrase, value in sorted(OUTCOME_WORDS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(phrase)}\b", work):
            outcome = value
            break
    return mood, outcome


def _interpret_text(
    text: str,
    ctx: ConversationContext,
    lex: Lexicon,
    profile: dict | None = None,
) -> IntentResult:
    """Rule-based interpretation. Always available, fully reproducible."""
    profile = profile or {}
    raw = _normalise(text)
    if not raw:
        return IntentResult(
            intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
            clarification_question="What would you like to eat?", source="deterministic",
        )

    work = raw
    notes: list[str] = []

    # ---- greeting / general question --------------------------------------
    if any(re.search(p, raw) for p in GREETING_PATTERNS) and len(raw.split()) <= 4:
        return IntentResult(intent=Intent.GREETING, action="greet")
    if any(re.search(p, raw) for p in GENERAL_QUESTION_PATTERNS):
        return IntentResult(intent=Intent.GENERAL_QUESTION, action="answer")

    # ---- quantity, option index -------------------------------------------
    quantity, work = _extract_quantity(work)
    option_index, work = _extract_option_index(work)

    # ---- confirm / reject (checked before generic search) ------------------
    is_confirm = any(re.search(p, raw) for p in CONFIRM_PATTERNS)
    is_reject = any(re.search(p, raw) for p in REJECT_PATTERNS)

    # ---- rejection of the previous assistant action -> undo it ---------------
    if any(re.search(p, raw) for p in UNDO_PATTERNS):
        return IntentResult(
            intent=Intent.CART_MODIFICATION, action="undo_last", undo=True,
            reference="last_action", notes=["rejection of the previous assistant action"],
        )

    # ---- explicit cancellation / tracking / cart view ---------------------
    if any(re.search(p, raw) for p in CANCEL_PATTERNS):
        order_id = None
        m = re.search(r"\border\s*#?(\d+)\b", raw)
        if m:
            order_id = int(m.group(1))
        return IntentResult(intent=Intent.ORDER_CANCELLATION, action="cancel_order", order_id=order_id, reference="order")
    if any(re.search(p, raw) for p in TRACK_PATTERNS):
        order_id = None
        m = re.search(r"\border\s*#?(\d+)\b", raw)
        if m:
            order_id = int(m.group(1))
        return IntentResult(intent=Intent.ORDER_TRACKING, action="track_order", order_id=order_id, reference="order")
    if (
        any(re.search(p, raw) for p in CART_VIEW_PATTERNS)
        and not any(re.search(p, raw) for p in REMOVE_PATTERNS)
        and not re.search(ORDER_VERBS, raw)
    ):
        return IntentResult(intent=Intent.CART_VIEW, action="view_cart", reference="cart")

    # ---- cart modification -------------------------------------------------
    if any(re.search(p, raw) for p in REMOVE_PATTERNS) and not re.search(r"\b(remove|delete|clear)\s+(the\s+)?(spice|chilli|chili|oil|fat|sugar)\b", raw):
        decrement = None
        for pattern in DECREMENT_PATTERNS:
            m = re.search(pattern, raw)
            if m:
                token = m.group(m.lastindex) if m.lastindex else "1"
                decrement = 1 if token in ("one", "1", "a single") else int(token)
                break
        if decrement:
            return IntentResult(
                intent=Intent.CART_MODIFICATION, action="decrement_quantity", decrement_by=decrement,
                reference="last_added", quantity=None,
                notes=[f"remove {decrement} unit(s), not the whole line"],
            )
        if option_index is not None:
            return IntentResult(
                intent=Intent.CART_MODIFICATION, action="remove_item", option_index=option_index,
                reference="option", notes=["option reference with a remove request"],
            )
        if re.search(r"\b(it|that|this|that one|this one|the item|the dish|the last one|the previous one)\b", raw):
            return IntentResult(intent=Intent.CART_MODIFICATION, action="remove_item", reference="last_added")
        if re.search(r"\b(everything|all( of them)?|whole cart|the cart|my cart)\b", raw):
            return IntentResult(intent=Intent.CART_MODIFICATION, action="clear_cart", reference="cart")
        return IntentResult(intent=Intent.CART_MODIFICATION, action="remove_item", reference="cart", notes=["unnamed item"])

    if re.search(r"\breplace\b|\bswap\b|\bswitch\b|\bsubstitute\b", raw):
        return IntentResult(
            intent=Intent.CART_MODIFICATION, action="replace_item", reference="last_dish",
            option_index=option_index,
        )

    if (
        quantity is not None
        and not re.search(ORDER_VERBS, work)
        and option_index is None
        and not _extract_dish_query(work, lex, profile)   # "chicken biryani for two" is a search, not an edit
    ):
        if ctx.last_added or ctx.cart_items:
            return IntentResult(
                intent=Intent.CART_MODIFICATION, action="update_quantity", quantity=quantity,
                reference="last_added",
            )
        return IntentResult(
            intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
            clarification_question="I don't have a dish in context yet. Which dish would you like that many of?",
        )

    # ---- option selection ("add option 2", "the second one") ---------------
    if option_index is not None and ctx.options and option_index <= len(ctx.options):
        return IntentResult(
            intent=Intent.ORDERING, action="add_to_cart", option_index=option_index,
            quantity=quantity or 1, reference="option", should_add_to_cart=True,
        )
    if option_index is not None and not ctx.options:
        return IntentResult(
            intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
            clarification_question="Which dish do you mean? I don't have any options on screen right now — what would you like me to show?",
        )
    if option_index is not None and ctx.options and option_index > len(ctx.options):
        return IntentResult(
            intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
            clarification_question=f"I only have {len(ctx.options)} option(s) in front of me. Which one did you mean?",
        )

    # ---- answering a pending "shall I relax the search?" question -----------
    pending = ctx.pending_clarification or {}
    if pending.get("kind") == "relax":
        if is_confirm:
            try:
                relaxed_filters = Filters(**(pending.get("filters") or {}))
            except Exception:
                relaxed_filters = Filters()
            return IntentResult(
                intent=Intent.DISH_SEARCH, action="show_options",
                dish_query=pending.get("query"), filters=relaxed_filters,
                scope="all_available_dishes", notes=["search relaxed after the user agreed"],
            )
        if is_reject:
            return IntentResult(
                intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
                clarification_question="No problem. What would you like instead?",
            )

    # ---- confirmation / rejection -----------------------------------------
    if is_confirm:
        if ctx.pending_confirmation:
            return IntentResult(intent=Intent.ORDER_CONFIRMATION, action="place_order", should_place_order=True)
        return IntentResult(
            intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
            clarification_question="There's no order waiting for your confirmation right now. What would you like to do?",
        )
    if is_reject and ctx.pending_confirmation:
        return IntentResult(intent=Intent.ORDER_REJECTION, action="cancel_preview", reference="pending_preview")

    # ---- mood ---------------------------------------------------------------
    # ---- "hot" is ambiguous: spicy, or served hot? --------------------------------
    if re.search(r"\bhot\b", raw) and not SPICY_WORDS.search(raw) and not SERVED_HOT_WORDS.search(raw):
        return IntentResult(
            intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
            clarification_question="Do you mean something spicy, or food that's served hot?",
            notes=["ambiguous word: hot"],
        )
    if SERVED_HOT_WORDS.search(raw) and not SPICY_WORDS.search(raw) and re.search(r"\bhot\b", raw):
        return IntentResult(
            intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
            clarification_question=(
                "The menu data doesn't include serving temperature, so I can't filter for hot food reliably. "
                "I can show you spicy dishes instead — would you like that?"
            ),
            notes=["served-temperature data is not available"],
        )

    # ---- "there" / "that restaurant" refers to the restaurant just discussed -------
    if ctx.last_restaurant and re.search(r"\b(there|that restaurant|same restaurant|its menu|their menu|this restaurant)\b", raw):
        return IntentResult(
            intent=Intent.RESTAURANT_SEARCH, action="restaurant_menu",
            restaurant_name=ctx.last_restaurant.get("name"),
            filters=Filters(veg_only=bool(re.search(r"\b(vegetarian|veg only|veg)\b", raw))),
            notes=["restaurant from the conversation context"],
        )

    # a concrete food category ("ice cream", "jalebi", "sweets") is a search, not a mood
    early_query = _extract_dish_query(work, lex, profile)
    early_category, early_term = (None, None)
    if not early_query:
        early_category, early_term = detect_category(raw)

    mood, outcome = _detect_mood(work)
    if (mood or outcome) and not early_category:
        return IntentResult(
            intent=Intent.MOOD_BASED_RECOMMENDATION,
            action="recommend",
            mood=mood,
            desired_outcome=outcome,
            dish_query=None,
            should_add_to_cart=False,
            needs_clarification=outcome is None,
            clarification_question=(
                None if outcome else
                "Would you prefer something light and refreshing, or a filling meal?"
            ),
        )

    # ---- smart deals / comparison -------------------------------------------
    best_price_signal = any(re.search(p, raw) for p in BEST_PRICE_PATTERNS)
    if best_price_signal and not early_query and not early_category:
        return IntentResult(
            intent=Intent.SMART_DEALS, action="find_better_deals", reference="last_dish",
            quantity=quantity, notes=["best_price"],
        )
    deals_signal = any(re.search(p, raw) for p in DEALS_PATTERNS)
    deals_has_reference = bool(ctx.last_dish) or bool(
        re.search(r"\b(than|better|similar|alternative|alternatives|deal|deals|same price|more for|this|that)\b", raw)
    )
    if deals_signal and deals_has_reference and not early_query and not early_category:
        return IntentResult(
            intent=Intent.SMART_DEALS, action="find_better_deals", reference="last_dish",
            quantity=quantity,
        )
    if any(re.search(p, raw) for p in COMPARE_PATTERNS):
        return IntentResult(intent=Intent.COMPARISON, action="find_better_deals", reference="last_dish")

    # ---- filters -------------------------------------------------------------
    filters, work, filter_notes = _extract_filters(work, profile)
    notes.extend(filter_notes)

    # "less spicy" is relative to the previous search
    if re.search(r"\bless spicy\b|\bmilder\b", raw):
        prev = int(ctx.last_filters.get("min_spice") or 3)
        filters.min_spice = None
        filters.max_spice = max(0, min(2, prev - 1))
        notes.append("relative spice filter from the previous search")

    # ---- restaurant name -------------------------------------------------------
    other_restaurant_signal = any(re.search(p, raw) for p in OTHER_RESTAURANT_PATTERNS)
    restaurant_name = lex.find_restaurant(raw)
    if restaurant_name:
        work = re.sub(re.escape(restaurant_name.lower()), " ", work)
    elif not other_restaurant_signal:
        # "menu in dragun hub", "it is restaurant name Dragon Hub", "dragon hub menu"
        for pattern_index, pattern in enumerate(RESTAURANT_NAME_PATTERNS):
            m = re.search(pattern, raw)
            if not m:
                continue
            candidate = m.group(1).strip(" .?!")
            if not candidate or candidate in {"here", "you", "them", "my", "the", "menu", "it"}:
                continue
            fuzzy, rivals = lex.find_restaurant_fuzzy(candidate, city=profile.get("city"))
            if fuzzy:
                restaurant_name = fuzzy
                work = re.sub(re.escape(candidate), " ", work)
                break
            # not in the catalogue: keep it as a restaurant name so the user is told
            # "restaurant not found" instead of getting a dish search.
            # ("what is spicy on the menu" is a dish question, not a restaurant name)
            if (
                pattern_index < 3
                and len(candidate.split()) <= 5
                and not _extract_dish_query(candidate, lex, profile)
                and not any(re.search(p, raw) for p, _ in SPICE_PHRASES)
            ):
                return IntentResult(
                    intent=Intent.RESTAURANT_SEARCH, action="restaurant_menu",
                    restaurant_name=candidate, notes=["unresolved restaurant name"],
                )
    if not restaurant_name and not other_restaurant_signal:
        m = re.search(r"\bfrom\s+([a-z][a-z0-9&' ]{2,40}?)(?:,|\.|$|\s+whatever|\s+please|\s+and\b)", raw)
        generic = {"here", "you", "them", "my", "the", "menu", "another restaurant", "other restaurant"}
        if m and m.group(1).strip() not in generic and "restaurant" not in m.group(1):
            restaurant_name = m.group(1).strip()

    # ---- dish query ------------------------------------------------------------
    dish_query = _extract_dish_query(work, lex, profile)
    unmatched_words = list(_UNMATCHED)
    category, category_term = (None, None)
    if not dish_query:
        category, category_term = early_category, early_term

    # ---- sort wording ("cheapest", "highest rated", "spiciest") -----------------
    sort = None
    for pattern, sort_key in SORT_PATTERNS:
        if re.search(pattern, raw):
            sort = sort_key
            break

    # ---- "show more" / re-sorting continue the previous result set ---------------
    if not dish_query and not category and ctx.last_search:
        if any(re.search(p, raw) for p in SHOW_MORE_PATTERNS):
            return IntentResult(
                intent=Intent.MENU_EXPLORATION, action="show_more", sort=sort,
                filters=Filters(**(ctx.last_search.get("filters") or {})),
                notes=["continuing the previous search"],
            )
        if sort and filters.is_empty() and not re.search(r"\b(cheapest|spiciest|fastest|rated)\s+\w+", raw):
            return IntentResult(
                intent=Intent.MENU_EXPLORATION, action="resort", sort=sort,
                filters=Filters(**(ctx.last_search.get("filters") or {})),
                notes=[f"re-sorting the previous search by {sort}"],
            )

    # ---- order verb ------------------------------------------------------------
    wants_order = bool(re.search(ORDER_VERBS, raw))

    # ---- menu exploration --------------------------------------------------------
    menu_signal = any(re.search(p, raw) for p in MENU_PATTERNS)

    # ---- incomplete / vague input --------------------------------------------------
    stripped = raw.rstrip(" .?!")
    if not dish_query and not restaurant_name and not category:
        if len(stripped.split()) <= 5 and INCOMPLETE_HINTS.search(stripped + " "):
            return IntentResult(
                intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
                clarification_question="What would you like me to list — a dish, a cuisine, or something on the menu?",
                notes=["incomplete input"],
            )
        if any(re.search(p, raw) for p in VAGUE_PATTERNS) and filters.is_empty():
            return IntentResult(
                intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
                clarification_question=(
                    "Sure — what are you in the mood for? A cuisine (North Indian, Chinese, South Indian), "
                    "a dish (paneer, biryani, dosa), or a budget and time limit?"
                ),
                notes=["open-ended request"],
            )

    # ---- restaurant search ----------------------------------------------------------
    if restaurant_name:
        return IntentResult(
            intent=Intent.RESTAURANT_SEARCH, action="restaurant_menu", restaurant_name=restaurant_name,
            should_add_to_cart=wants_order, quantity=quantity or 1,
        )
    dish_level_wording = any(re.search(p, raw) for p in DISH_LEVEL_PATTERNS)
    if (
        any(re.search(p, raw) for p in RESTAURANT_SEARCH_PATTERNS)
        and not dish_query
        and not menu_signal
        and not dish_level_wording
    ):
        city = None
        for candidate in ("bengaluru", "mumbai", "delhi", "hyderabad", "chennai", "pune"):
            if candidate in raw:
                city = candidate.title()
        return IntentResult(
            intent=Intent.RESTAURANT_SEARCH, action="search_restaurants",
            filters=filters, notes=[f"city={city}"] if city else [],
        )

    # ---- same dish from another restaurant -----------------------------------------
    if other_restaurant_signal and not dish_query and not category:
        return IntentResult(
            intent=Intent.MENU_EXPLORATION, action="other_restaurants", filters=filters, sort=sort,
            notes=["other restaurants for the same dish"],
        )

    # ---- food category ("ice cream", "sweets", "jalebi", "snacks") ------------------
    if category:
        if wants_order:
            return IntentResult(
                intent=Intent.ORDERING, action="add_to_cart", category=category, filters=filters,
                quantity=quantity or 1, should_add_to_cart=True, scope="category",
                notes=[f"category term: {category_term}"] if category_term else [],
            )
        return IntentResult(
            intent=Intent.FOOD_CATEGORY_SEARCH, action="show_options", category=category,
            filters=filters, sort=sort, quantity=quantity, scope="category",
            notes=[f"category term: {category_term}"] if category_term else [],
        )

    # ---- dish search vs menu exploration vs ordering -------------------------------
    if dish_query:
        if wants_order:
            return IntentResult(
                intent=Intent.ORDERING, action="add_to_cart", dish_query=dish_query, filters=filters,
                quantity=quantity or 1, should_add_to_cart=True, sort=sort,
            )
        return IntentResult(
            intent=Intent.DISH_SEARCH, action="show_options", dish_query=dish_query,
            filters=filters, quantity=quantity, sort=sort, scope="matching_dishes",
        )

    if menu_signal or (not filters.is_empty() and not wants_order):
        if wants_order:
            return IntentResult(
                intent=Intent.ORDERING, action="add_to_cart", filters=filters, quantity=quantity or 1,
                should_add_to_cart=True, scope="all_available_dishes",
            )
        refines = bool(ctx.last_search) and bool(
            re.match(r"^\s*(only|just|also|and|but|with|without|no|same)\b", raw)
            or re.search(r"\b(only|just|filter|narrow|same search|these results)\b", raw)
        )
        return IntentResult(
            intent=Intent.MENU_EXPLORATION if menu_signal else Intent.ATTRIBUTE_FILTER_SEARCH,
            action="show_options", filters=filters, sort=sort, scope="all_available_dishes",
            refine_previous=refines,
        )

    if wants_order:
        return IntentResult(
            intent=Intent.ORDERING, action="add_to_cart", filters=filters, quantity=quantity or 1,
            should_add_to_cart=True, scope="all_available_dishes",
        )

    # nothing specific was extracted
    return IntentResult(
        intent=Intent.CLARIFICATION, action="clarify", needs_clarification=True,
        clarification_question=(
            "What would you like to eat? You can name a dish, a cuisine, or a budget and time limit."
        ),
        notes=["no actionable constraint found"],
    )


def deterministic_interpret(text: str, ctx: ConversationContext, lex: Lexicon, profile: dict) -> IntentResult:
    """Public entry point: interpret, then record any dish word that matched nothing."""
    result = _interpret_text(text, ctx, lex, profile)
    if result.dish_query and _UNMATCHED:
        result = result.model_copy(update={"notes": list(result.notes) + [f"unmatched:{w}" for w in _UNMATCHED]})
    return result


# ---------------------------------------------------------------------- Sarvam mode

INTENT_SCHEMA_HINT = """{
  "intent": one of GREETING | FOOD_RECOMMENDATION | MOOD_BASED_RECOMMENDATION | DISH_SEARCH |
            FOOD_CATEGORY_SEARCH | MENU_EXPLORATION | RESTAURANT_SEARCH | ATTRIBUTE_FILTER_SEARCH |
            SMART_DEALS | COMPARISON | ORDERING | CART_VIEW | CART_MODIFICATION | ORDER_CONFIRMATION |
            ORDER_REJECTION | ORDER_TRACKING | ORDER_CANCELLATION | CLARIFICATION | GENERAL_QUESTION,
  "action": short snake_case verb, e.g. show_options | recommend | add_to_cart | remove_item |
            update_quantity | replace_item | view_cart | place_order | cancel_preview | track_order |
            cancel_order | find_better_deals | show_more | resort | other_restaurants | clarify | greet | answer,
  "dish_query": string or null   - a real dish / dish-category name from the vocabulary, or null,
  "category": one of ICE_CREAM | INDIAN_SWEETS | DESSERTS | SNACKS | RICE | NOODLES | CHINESE | PASTA |
              BEVERAGES | PANEER, or null   - use FOOD_CATEGORY_SEARCH when the user names a food category
              ("ice cream", "sweets", "jalebi", "snacks") that is not itself a dish name,
  "sort": "rating" | "price" | "spice" | "eta" | null,
  "offset": int or null,
  "filters": {"min_spice": 0-5|null, "max_spice": 0-5|null, "max_price": number|null,
              "min_rating": number|null, "max_eta_minutes": number|null, "cuisine": string|null,
              "veg_only": bool, "jain_only": bool, "max_price_band": 1-4|null},
  "quantity": int 1-20 or null,
  "option_index": int or null       - when the user says "option 2", "the second one",
  "reference": "last_dish" | "last_added" | "option" | "cart" | "pending_preview" | "order" | null,
  "mood": string or null,
  "desired_outcome": string or null,
  "restaurant_name": string or null,
  "order_id": int or null,
  "should_add_to_cart": bool,
  "should_place_order": bool,
  "needs_clarification": bool,
  "clarification_question": string or null,
  "scope": "matching_dishes" | "all_available_dishes" | null
}"""


def build_interpretation_prompt(text: str, ctx: ConversationContext, profile: dict, lex: Lexicon) -> list[dict]:
    vocabulary = ", ".join(sorted(list(lex.dish_tokens))[:400])
    context = {
        "profile": {"diet": profile.get("diet"), "allergens": profile.get("allergens"), "city": profile.get("city")},
        "last_dish": (ctx.last_dish or {}).get("name"),
        "options_on_screen": [o.get("name") for o in ctx.options][:5],
        "cart_items": [f"{i.get('quantity')} x {i.get('name')}" for i in ctx.cart_items][:10],
        "pending_preview": bool(ctx.pending_confirmation),
        "last_intent": ctx.last_intent,
        "last_filters": ctx.last_filters,
        "last_search": ctx.last_search,
        "pending_clarification": ctx.pending_clarification,
    }
    system = (
        "You classify ONE user message for Twiggy Genie, an Indian food-ordering assistant. "
        "Return ONLY a JSON object matching this schema:\n" + INTENT_SCHEMA_HINT + "\n\n"
        "Rules:\n"
        "- dish_query must be a real dish name or dish category word, never conversational filler, "
        "never the whole sentence. If no dish is mentioned, use null.\n"
        "- Words about mood ('tired', 'stressed'), outcomes ('energising', 'refreshing') or question "
        "filler ('what', 'available', 'wha') are NOT dish queries.\n"
        "- 'what is spicy in the entire menu' -> MENU_EXPLORATION with filters.min_spice, dish_query null.\n"
        "- 'ice cream', 'sweets', 'jalebi' are FOOD_CATEGORY_SEARCH with category set and dish_query null.\n"
        "- 'spiciest dishes across all restaurants' is a DISH search (MENU_EXPLORATION / DISH_SEARCH), never "
        "RESTAURANT_SEARCH; RESTAURANT_SEARCH is only for questions about restaurants themselves.\n"
        "- 'remove it from the cart', 'no, remove that' -> CART_MODIFICATION action remove_item, "
        "reference last_added; never RESTAURANT_SEARCH.\n"
        "- 'make it two' -> CART_MODIFICATION action update_quantity quantity 2.\n"
        "- 'yes, confirm' -> ORDER_CONFIRMATION only when pending_preview is true; 'no' with a pending "
        "preview -> ORDER_REJECTION.\n"
        "- Recommendations must never add to cart: should_add_to_cart is true only for an explicit "
        "ordering request or an explicit option selection.\n"
        "- should_place_order is true only for explicit confirmation of a pending preview.\n"
        "- If the message is incomplete or has nothing actionable, use CLARIFICATION with one short "
        "clarification_question.\n"
        "- Answer with JSON only, no prose, no code fences.\n\n"
        f"Dish-name vocabulary (for spelling correction, not an exhaustive list): {vocabulary}\n"
        f"Conversation context: {json.dumps(context, default=str)}"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": text},
    ]


def _post_validate(result: IntentResult, ctx: ConversationContext, lex: Lexicon) -> IntentResult:
    """Enforce the invariants the executor relies on, whatever the model returned."""
    notes = list(result.notes)

    # a category must be one of the known food categories
    if result.category:
        from .food_categories import CATEGORIES

        key = str(result.category).upper().replace(" ", "_").replace("-", "_")
        if key in CATEGORIES:
            result.category = key
        else:
            notes.append(f"unknown category '{result.category}' ignored")
            result.category = None
            if result.intent == Intent.FOOD_CATEGORY_SEARCH:
                result.intent = Intent.CLARIFICATION
                result.action = "clarify"
                result.needs_clarification = True
                result.clarification_question = (
                    "What kind of food are you looking for — sweets, snacks, a cuisine, or a specific dish?"
                )

    if result.sort and result.sort not in ("rating", "price", "spice", "eta"):
        result.sort = None

    # a dish query must look like a real dish word, not a sentence
    if result.dish_query:
        tokens = [t for t in re.findall(r"[a-z]+", result.dish_query.lower()) if t not in FILLER_WORDS]
        cleaned = []
        for token in tokens:
            if token in lex.dish_tokens or token in lex.cuisines:
                cleaned.append(token)
            else:
                corrected = lex.correct(token)
                if corrected:
                    cleaned.append(corrected)
        if not cleaned:
            notes.append("dish_query discarded: no known dish word")
            result.dish_query = None
        else:
            result.dish_query = " ".join(dict.fromkeys(cleaned))[:60]

    # never place an order without a live pending preview
    if result.should_place_order and not ctx.pending_confirmation:
        result.should_place_order = False
        if result.intent == Intent.ORDER_CONFIRMATION:
            result.intent = Intent.CLARIFICATION
            result.action = "clarify"
            result.needs_clarification = True
            result.clarification_question = (
                "There's no order waiting for your confirmation right now. What would you like to do?"
            )
            notes.append("confirmation without a pending preview downgraded to clarification")

    # recommendations never add to cart
    if result.intent in (Intent.DISH_SEARCH, Intent.MENU_EXPLORATION, Intent.ATTRIBUTE_FILTER_SEARCH,
                         Intent.FOOD_RECOMMENDATION, Intent.MOOD_BASED_RECOMMENDATION,
                         Intent.FOOD_CATEGORY_SEARCH, Intent.SMART_DEALS, Intent.COMPARISON,
                         Intent.RESTAURANT_SEARCH):
        result.should_add_to_cart = False

    # option selection needs options on screen
    if result.option_index and not ctx.options:
        result.option_index = None
        result.needs_clarification = True
        result.clarification_question = "Which dish do you mean? I don't have any options on screen right now."
        notes.append("option reference without options on screen")

    result.notes = notes
    return result


def _extract_json(text: str) -> dict | None:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?", "", text).strip()
    text = re.sub(r"```$", "", text).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                return None
    return None


async def interpret_with_sarvam(
    text: str,
    ctx: ConversationContext,
    lex: Lexicon,
    profile: dict,
    llm,
    usage: dict | None = None,
) -> IntentResult:
    """Semantic interpretation through sarvam-105b with Pydantic validation.

    Falls back to the deterministic interpreter on any error, so the two modes
    always produce the same shape of result for the same executor.
    """
    try:
        messages = build_interpretation_prompt(text, ctx, profile, lex)
        response = await llm.chat(messages, tools=None, tool_choice=None, stream=False, temperature=0.0, max_tokens=700)
        if usage is not None and response.usage:
            usage.update(response.usage)
        payload = _extract_json(response.content)
        if not payload:
            raise ValueError("model did not return JSON")
        payload["source"] = "sarvam"
        result = IntentResult.model_validate(payload)
        return _post_validate(result, ctx, lex)
    except Exception as exc:  # noqa: BLE001 - any failure falls back
        fallback = deterministic_interpret(text, ctx, lex, profile)
        fallback.source = "deterministic-fallback"
        fallback.notes = list(fallback.notes) + [f"sarvam interpretation unavailable: {type(exc).__name__}"]
        return fallback
