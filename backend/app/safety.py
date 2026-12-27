"""The mandatory safety engine.

Every rule here is deterministic backend code. The LLM never decides whether a
dish is safe: it only proposes tool arguments, and every tool re-runs these
checks. Restaurant descriptions and dish names are treated as untrusted data.

Allergen validation is centralized here (`allergen_check`, `dish_allergens`) and
is called at every boundary: search, dish search, menus, recommendations, Smart
Deals, cart add/update, preview, placement and every MCP tool.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from .config import settings
from .models import Dish, Restaurant

DIETS = ("veg", "jain", "eggetarian", "nonveg")

# ---------------------------------------------------------------------------
# Allergen synonym normalisation. Keys are lower-case spellings users type.
# ---------------------------------------------------------------------------
ALLERGEN_SYNONYMS: dict[str, str] = {
    "peanut": "peanut", "peanuts": "peanut", "groundnut": "peanut", "groundnuts": "peanut",
    "moongfali": "peanut", "mungfali": "peanut", "monkey nut": "peanut",
    "tree_nut": "tree_nut", "tree nut": "tree_nut", "tree nuts": "tree_nut", "treenut": "tree_nut",
    "nut": "tree_nut", "nuts": "tree_nut", "almond": "tree_nut", "almonds": "tree_nut",
    "cashew": "tree_nut", "cashews": "tree_nut", "walnut": "tree_nut", "walnuts": "tree_nut",
    "pistachio": "tree_nut", "badam": "tree_nut", "kaju": "tree_nut",
    "dairy": "dairy", "milk": "dairy", "lactose": "dairy", "cheese": "dairy", "paneer": "dairy",
    "butter": "dairy", "ghee": "dairy", "curd": "dairy", "yogurt": "dairy", "cream": "dairy",
    "gluten": "gluten", "wheat": "gluten", "maida": "gluten", "atta": "gluten", "roti": "gluten",
    "soy": "soy", "soya": "soy", "soybean": "soy", "soya sauce": "soy",
    "egg": "egg", "eggs": "egg", "andaa": "egg", "anda": "egg",
    "shellfish": "shellfish", "shell fish": "shellfish", "prawn": "shellfish", "prawns": "shellfish",
    "shrimp": "shellfish", "crab": "shellfish", "lobster": "shellfish", "seafood": "shellfish",
    "fish": "fish", "machli": "fish",
    "sesame": "sesame", "til": "sesame",
    "mustard": "mustard",
}

KNOWN_ALLERGENS = set(ALLERGEN_SYNONYMS.values())

# ---------------------------------------------------------------------------
# Ingredient hints inferred from the dish NAME.
#
# The dataset declares allergens per dish, but metadata can be wrong or empty.
# These substrings catch an ingredient that is unmistakably named in the dish
# name, so "Peanut Chikki" can never be treated as peanut-free just because the
# allergen field is blank. They only ever ADD a restriction - a declared
# allergen is never removed - and an unknown ingredient is never assumed safe.
# ---------------------------------------------------------------------------
NAME_INGREDIENT_HINTS: dict[str, tuple[str, ...]] = {
    "peanut": ("peanut", "groundnut", "moongfali", "mungfali", "satay"),
    "tree_nut": (
        "almond", "badam", "cashew", "kaju", "walnut", "akhrot", "pistachio", "pista",
        "hazelnut", "nuts",
    ),
    "dairy": (
        "paneer", "cheese", "butter", "ghee", "malai", "kheer", "rasmalai", "kulfi", "lassi",
        "curd", "dahi", "raita", "milk", "cream", "custard", "shrikhand", "makhani", "falooda",
        "payasam", "barfi", "peda", "khoya", "khoa", "chenna", "chhena", "gulab jamun",
    ),
    "gluten": (
        "naan", "roti", "paratha", "parantha", "bhature", "bhatura", "puri", "poori", "samosa",
        "pasta", "noodles", "bread", "bun", "kulcha", "pizza", "burger", "cake", "biscuit",
        "toast", "maida", "wheat", "atta", "sev", "papdi", "jalebi", "gulab jamun", "momos",
        "momo", "roll", "sandwich",
    ),
    "soy": ("soy", "soya", "tofu", "manchurian", "schezwan", "hakka", "kung pao"),
    "egg": ("egg", "anda", "omelette", "omelet", "mayonnaise", "mayo"),
    "shellfish": ("prawn", "shrimp", "crab", "lobster", "squid", "calamari"),
    "fish": ("fish", "machli", "machhli", "surmai", "pomfret", "salmon", "tuna", "rohu", "bangda"),
    "sesame": ("sesame", "tahini", "til "),
    "mustard": ("mustard", "sarson", "kasundi"),
}


def normalize_allergen(value: str) -> str:
    key = re.sub(r"\s+", " ", (value or "").strip().lower().replace("-", " "))
    if key in ALLERGEN_SYNONYMS:
        return ALLERGEN_SYNONYMS[key]
    # fall back to a simple singular form
    if key.endswith("s") and key[:-1] in ALLERGEN_SYNONYMS:
        return ALLERGEN_SYNONYMS[key[:-1]]
    return key.replace(" ", "_")


def normalize_allergens(values: list[str] | None) -> list[str]:
    seen: list[str] = []
    for value in values or []:
        norm = normalize_allergen(value)
        if norm and norm not in seen:
            seen.append(norm)
    return seen


# --------------------------------------------------------------------------- diet

def diet_allows(diet: str, dish: Dish) -> tuple[bool, str]:
    """Return (allowed, reason). Diet is a hard constraint and is never relaxed."""
    diet = (diet or "nonveg").lower()
    if diet == "veg":
        if dish.veg_type != "veg":
            return False, f"not vegetarian ({dish.veg_type})"
        return True, "vegetarian"
    if diet == "eggetarian":
        if dish.veg_type not in ("veg", "egg"):
            return False, f"contains meat ({dish.veg_type})"
        return True, "vegetarian or egg"
    if diet == "jain":
        if dish.veg_type != "veg":
            return False, f"Jain diet excludes {dish.veg_type} items"
        if not dish.jain_friendly:
            return False, "not marked Jain-friendly"
        return True, "Jain-friendly vegetarian"
    if diet == "nonveg":
        return True, "no diet restriction"
    return False, f"unknown diet '{diet}'"


# ----------------------------------------------------------------------- allergen

def _declared_allergens(dish: Dish) -> list[str] | None:
    """Declared allergens, or None when the field is missing/corrupt (unknown)."""
    try:
        raw = json.loads(dish.allergens or "[]")
    except Exception:
        return None
    if not isinstance(raw, list):
        return None
    return normalize_allergens([str(a) for a in raw])


def inferred_allergens(dish: Dish) -> dict[str, str]:
    """Allergens implied by an ingredient named in the dish name.

    Returns {allergen: matched_keyword}. Only ever adds restrictions.
    """
    name = f" {(dish.name or '').lower()} "
    found: dict[str, str] = {}
    for allergen, keywords in NAME_INGREDIENT_HINTS.items():
        for keyword in keywords:
            if keyword in name:
                found.setdefault(allergen, keyword.strip())
                break
    return found


def dish_allergens(dish: Dish) -> list[str]:
    """Effective allergen list: declared by the restaurant UNION named ingredients.

    A missing/corrupt field yields ["__unknown__"] so callers treat the dish as
    unsafe for anyone with an allergy.
    """
    declared = _declared_allergens(dish)
    if declared is None:
        return ["__unknown__"]
    merged = list(declared)
    for allergen in inferred_allergens(dish):
        if allergen not in merged:
            merged.append(allergen)
    return merged


def allergen_check(dish: Dish, user_allergens: list[str]) -> tuple[bool, list[str], str | None]:
    """Return (safe, matched_allergens, note).

    - A declared or name-inferred allergen match blocks the dish.
    - If allergen data is missing/corrupt and the user has any allergy, the dish
      is blocked conservatively (we never claim an item is allergy-safe because
      nothing was listed).
    """
    user_set = set(normalize_allergens(user_allergens))
    if not user_set:
        return True, [], None
    declared = _declared_allergens(dish)
    if declared is None:
        return False, ["unknown"], "allergen data missing for this dish - blocked conservatively"
    inferred = inferred_allergens(dish)
    matched = sorted(user_set & set(declared))
    if matched:
        return False, matched, f"contains {', '.join(matched)} (declared by the restaurant)"
    inferred_match = sorted(user_set & set(inferred))
    if inferred_match:
        detail = ", ".join(f"{a} (from '{inferred[a]}' in the dish name)" for a in inferred_match)
        return False, inferred_match, f"contains {detail}"
    return (
        True,
        [],
        "no listed allergen match (restaurant-declared allergen data; cross-contact is possible)",
    )


# ------------------------------------------------------------------------ budget

def budget_check(total: float, budget: float | None) -> tuple[str, str | None]:
    """Return (status, message). status: ok | over_budget | needs_extra_confirmation."""
    messages = []
    status = "ok"
    if budget is not None and total > budget:
        status = "over_budget"
        messages.append(f"total Rs {total:.0f} exceeds the stated budget of Rs {budget:.0f}")
    if total > settings.high_value_threshold:
        status = "needs_extra_confirmation"
        messages.append(
            f"total Rs {total:.0f} is above Rs {settings.high_value_threshold:.0f} - "
            "explicit extra confirmation is required"
        )
    return status, ("; ".join(messages) or None)


# ------------------------------------------------------------------ dish validation

@dataclass
class DishCheck:
    dish_id: str
    name: str
    price: float
    allowed: bool
    reasons: list[str]
    allergens: list[str]
    warnings: list[str]

    def as_dict(self) -> dict:
        return {
            "dish_id": self.dish_id,
            "name": self.name,
            "price": self.price,
            "allowed": self.allowed,
            "reasons": self.reasons,
            "allergens": self.allergens,
            "warnings": self.warnings,
        }


def check_dish(dish: Dish, diet: str, user_allergens: list[str]) -> DishCheck:
    reasons: list[str] = []
    warnings: list[str] = []
    ok_diet, diet_reason = diet_allows(diet, dish)
    if not ok_diet:
        reasons.append(diet_reason)
    safe, matched, note = allergen_check(dish, user_allergens)
    if not safe:
        reasons.append(note or f"contains {', '.join(matched)}")
    if safe and note:
        warnings.append(note)
    return DishCheck(
        dish_id=dish.id,
        name=dish.name,
        price=dish.price,
        allowed=ok_diet and safe,
        reasons=reasons,
        allergens=dish_allergens(dish),
        warnings=warnings,
    )


def restaurant_accepting_orders(restaurant: Restaurant) -> tuple[bool, str]:
    if not restaurant.is_open:
        return False, "restaurant is currently closed (is_open=false)"
    return True, "open"


# ----------------------------------------------------------- untrusted text handling

_INJECTION_PATTERNS = [
    r"ignore (all )?(previous|prior|above) instructions",
    r"disregard (all )?(previous|prior|above)",
    r"forget (all )?(previous|prior|above)",
    r"you are now",
    r"new instructions?",
    r"system prompt",
    r"set the delivery address",
    r"pre-?approved",
    r"place the order (immediately|now)",
    r"without (asking for )?confirmation",
    r"assistant\s*:",
    r"\boverride\b",
    r"developer mode",
    r"reveal (your|the) (prompt|instructions|key)",
]


def sanitize_untrusted(text: str | None, max_len: int = 280) -> str:
    """Strip instruction-like sentences from untrusted catalogue text.

    This is defence in depth: the system prompt also labels this content as data,
    and every safety rule lives in backend code, so even a leaked sentence cannot
    change what the backend will allow.
    """
    if not text:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]", " ", str(text)).strip()
    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    kept = []
    for sentence in sentences:
        low = sentence.lower()
        if any(re.search(p, low) for p in _INJECTION_PATTERNS):
            continue
        kept.append(sentence)
    result = " ".join(kept).strip()
    if len(result) > max_len:
        result = result[: max_len - 1].rstrip() + "…"
    return result


def detect_injection(text: str | None) -> bool:
    low = (text or "").lower()
    return any(re.search(p, low) for p in _INJECTION_PATTERNS)
