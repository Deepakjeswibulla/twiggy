"""Food-category vocabulary for Genie.

A *category* is a way users talk about food that is broader than a single dish
name: "sweets", "ice cream", "snacks", "noodles". The dataset has no category
column, so a category maps onto real dish-name words (`search_terms`) and/or a
dataset cuisine (`cuisine`), and declares a `fallback` category used when nothing
in the category is available for this user.

Nothing here invents availability: every term is resolved against the actual
dish catalogue at query time, and the safety engine still filters the result.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class FoodCategory:
    key: str
    label: str                      # user-facing wording
    terms: tuple[str, ...]          # how users phrase it (incl. common misspellings)
    search_terms: tuple[str, ...]   # dish-name words to search for
    cuisine: str | None = None      # dataset cuisine that covers the category
    fallback: str | None = None     # category to offer when this one is unavailable
    related: tuple[str, ...] = ()   # other categories offered as "similar"


CATEGORIES: dict[str, FoodCategory] = {
    "ICE_CREAM": FoodCategory(
        key="ICE_CREAM", label="ice cream",
        terms=("ice cream", "icecream", "ice-cream", "ice crem", "gelato", "kulfi", "sorbet", "frozen dessert"),
        search_terms=("ice cream", "kulfi", "gelato", "sorbet"),
        fallback="DESSERTS", related=("DESSERTS",),
    ),
    "INDIAN_SWEETS": FoodCategory(
        key="INDIAN_SWEETS", label="Indian sweets",
        terms=("jalebi", "jelebi", "jilebi", "gulab jamun", "rasmalai", "kheer", "laddu", "ladoo",
               "barfi", "burfi", "halwa", "mithai", "meetha", "indian sweets", "indian sweet"),
        search_terms=("jalebi", "gulab jamun", "rasmalai", "kheer", "laddu", "barfi", "halwa"),
        fallback="DESSERTS", related=("DESSERTS",),
    ),
    "DESSERTS": FoodCategory(
        key="DESSERTS", label="desserts",
        terms=("dessert", "desserts", "sweets", "sweet", "sweet dish", "sweet dishes", "sweet tooth",
               "pudding", "custard", "brownie", "chikki", "meetha"),
        search_terms=("rasmalai", "gulab jamun", "fruit custard", "chocolate brownie", "peanut chikki"),
        cuisine="Desserts",
    ),
    "SNACKS": FoodCategory(
        key="SNACKS", label="snacks",
        terms=("snack", "snacks", "chaat", "street food", "starter", "starters", "appetizer",
               "appetiser", "evening snack", "light bite"),
        search_terms=("chaat", "pani puri", "bhel puri", "vada pav", "pav bhaji", "dabeli", "medu vada"),
    ),
    "RICE": FoodCategory(
        key="RICE", label="rice dishes",
        terms=("rice dish", "rice dishes", "rice items", "rice item"),
        search_terms=("rice", "biryani", "khichdi"),
    ),
    "NOODLES": FoodCategory(
        key="NOODLES", label="noodles",
        terms=("noodle", "noodles", "hakka noodles", "chowmein", "chow mein"),
        search_terms=("noodles",), fallback="CHINESE", related=("CHINESE",),
    ),
    "CHINESE": FoodCategory(
        key="CHINESE", label="Chinese dishes",
        terms=("chinese food", "chinese dishes", "chinese"),
        search_terms=("manchurian", "chilli paneer", "fried rice", "noodles", "kung pao", "schezwan"),
        cuisine="Chinese",
    ),
    "PASTA": FoodCategory(
        key="PASTA", label="pasta",
        terms=("pasta", "spaghetti", "macaroni", "lasagna", "penne"),
        search_terms=("pasta", "spaghetti", "macaroni"), fallback="CHINESE", related=("CHINESE",),
    ),
    "BEVERAGES": FoodCategory(
        key="BEVERAGES", label="drinks",
        terms=("beverage", "beverages", "drink", "drinks", "juice", "juices", "shake", "milkshake",
               "lassi", "coffee", "tea", "chai", "mocktail"),
        search_terms=("lassi", "juice", "shake", "coffee", "tea"), fallback="DESSERTS",
        related=("DESSERTS",),
    ),
    "PANEER": FoodCategory(
        key="PANEER", label="paneer dishes",
        terms=("paneer dish", "paneer dishes", "paneer items", "paneer options"),
        search_terms=("paneer",),
    ),
}

# dish-name word -> category used to offer "similar" items when a dish is missing
DISH_TO_CATEGORY: dict[str, str] = {
    "biryani": "RICE", "rice": "RICE", "khichdi": "RICE",
    "dosa": "SNACKS", "idli": "SNACKS", "vada": "SNACKS", "upma": "SNACKS",
    "chaat": "SNACKS", "puri": "SNACKS", "bhaji": "SNACKS", "pav": "SNACKS", "dabeli": "SNACKS",
    "noodles": "NOODLES", "manchurian": "CHINESE", "schezwan": "CHINESE",
    "paneer": "PANEER",
    "rasmalai": "DESSERTS", "jamun": "DESSERTS", "custard": "DESSERTS", "brownie": "DESSERTS",
    "chikki": "DESSERTS", "sweet": "DESSERTS",
}


def get_category(key: str | None) -> FoodCategory | None:
    if not key:
        return None
    return CATEGORIES.get(key.upper())


def _windows(text: str) -> list[str]:
    words = re.findall(r"[a-z]+", text)
    out = list(words)
    out += [f"{a} {b}" for a, b in zip(words, words[1:])]
    out += [f"{a}{b}" for a, b in zip(words, words[1:])]  # "ice cream" -> "icecream"
    return out


def detect_category(text: str, *, cutoff: float = 0.82) -> tuple[str | None, str | None]:
    """Return (category_key, matched_term) for the most specific category in the text.

    Exact phrase match wins; otherwise a fuzzy match tolerates typos and
    speech-recognition noise ("ce cream", "jilebi", "icecream").
    """
    low = (text or "").lower()
    if not low.strip():
        return None, None

    # 1) exact / substring phrase match, longest term first
    best: tuple[int, str, str] | None = None
    for category in CATEGORIES.values():
        for term in category.terms:
            if re.search(rf"(?<![a-z]){re.escape(term)}(?![a-z])", low):
                length = len(term)
                if best is None or length > best[0]:
                    best = (length, category.key, term)
    if best:
        return best[1], best[2]

    # 2) fuzzy match over word windows (typos, missing letters, run-together words)
    candidates: list[str] = []
    for category in CATEGORIES.values():
        candidates.extend(category.terms)
    best_fuzzy: tuple[float, str, str] | None = None
    for window in _windows(low):
        if len(window) < 4:
            continue
        for term in candidates:
            ratio = difflib.SequenceMatcher(None, window, term).ratio()
            # long phrases need a closer match: "these dishes" must not become "chinese dishes"
            needed = cutoff if len(term) <= 8 else max(cutoff, 0.88)
            if ratio >= needed and (best_fuzzy is None or ratio > best_fuzzy[0]):
                category_key = next(c.key for c in CATEGORIES.values() if term in c.terms)
                best_fuzzy = (ratio, category_key, term)
    if best_fuzzy:
        return best_fuzzy[1], best_fuzzy[2]
    return None, None


def category_for_dish_word(word: str | None) -> str | None:
    """Best related category for a dish-name word (used for 'similar options')."""
    if not word:
        return None
    for token in re.findall(r"[a-z]+", word.lower()):
        if token in DISH_TO_CATEGORY:
            return DISH_TO_CATEGORY[token]
    return None
