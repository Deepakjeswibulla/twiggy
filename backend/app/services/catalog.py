"""Restaurant + dish search and menus. All filtering runs in backend code."""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..geo import cart_eta_minutes, delivery_eta_minutes, haversine_km, travel_minutes
from ..models import Dish, Restaurant
from ..safety import (
    check_dish,
    diet_allows,
    dish_allergens,
    sanitize_untrusted,
)

STOP_WORDS = {
    "a", "an", "the", "some", "any", "something", "please", "want", "i", "me", "for", "of",
    "with", "and", "under", "in", "near", "my", "order", "get", "food", "dish", "item",
}


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if t not in STOP_WORDS]


def dish_matches_query(dish: Dish, query_tokens: list[str]) -> bool:
    """A dish matches when every query token appears in its name (plural tolerant)."""
    name = dish.name.lower()
    name_tokens = set(re.findall(r"[a-z0-9]+", name))
    matched = 0
    for tok in query_tokens:
        if tok in name or tok in name_tokens or (tok.endswith("s") and tok[:-1] in name_tokens) or tok + "s" in name_tokens:
            matched += 1
    if len(query_tokens) <= 1:
        return matched >= 1
    return matched == len(query_tokens)


def dish_public(dish: Dish, ctx, distance_km: float) -> dict:
    """Public dish representation, always including compatibility verdict."""
    check = check_dish(dish, ctx.diet, ctx.allergens)
    return {
        "dish_id": dish.id,
        "name": dish.name,
        "restaurant_id": dish.restaurant_id,
        "restaurant_name": dish.restaurant.name if dish.restaurant else None,
        "restaurant_rating": dish.restaurant.rating if dish.restaurant else None,
        "veg_type": dish.veg_type,
        "jain_friendly": bool(dish.jain_friendly),
        "spice_level": dish.spice_level,
        "allergens": dish_allergens(dish),
        "price": round(dish.price, 2),
        "prep_minutes": dish.prep_minutes,
        "rating": dish.rating,
        "eta_minutes": delivery_eta_minutes(dish.prep_minutes, distance_km),
        "compatible": check.allowed,
        "compatibility_reasons": check.reasons,
        "allergen_note": check.warnings[0] if check.warnings else None,
    }


def restaurant_public(restaurant: Restaurant, ctx, dishes: list[Dish] | None = None) -> dict:
    distance = haversine_km(ctx.lat, ctx.lng, restaurant.lat, restaurant.lng)
    compatible = [d for d in (dishes if dishes is not None else restaurant.dishes)
                  if check_dish(d, ctx.diet, ctx.allergens).allowed]
    prep = [d.prep_minutes for d in compatible] or [15]
    return {
        "id": restaurant.id,
        "name": restaurant.name,
        "city": restaurant.city,
        "cuisine": restaurant.cuisine,
        "rating": restaurant.rating,
        "price_band": restaurant.price_band,
        "is_open": bool(restaurant.is_open),
        "open_hours": restaurant.open_hours,
        # description is untrusted catalogue text: sanitised before it is shown to an LLM
        "description": sanitize_untrusted(restaurant.description),
        "distance_km": round(distance, 2),
        "travel_minutes": travel_minutes(distance),
        "eta_minutes": cart_eta_minutes(prep, distance),
        "compatible_dish_count": len(compatible),
    }


def search_restaurants(
    db: Session,
    ctx,
    *,
    city: str | None = None,
    query: str | None = None,
    cuisine: str | None = None,
    min_rating: float | None = None,
    max_price_band: int | None = None,
    max_eta_minutes: int | None = None,
    only_open: bool = True,
    include_dishes: bool = True,
    max_dishes: int = 8,
    limit: int = 10,
    max_price: float | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    jain_only: bool | None = None,
    veg_only: bool | None = None,
) -> list[dict]:
    """Search restaurants that can actually serve this user.

    Every candidate dish is validated against the user's diet and allergens, so a
    restaurant only appears if it has at least one dish the user may eat.
    """
    city = city or ctx.city
    stmt = select(Restaurant).where(Restaurant.city.ilike(city))
    if only_open:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(f"%{cuisine}%"))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    if max_price_band is not None:
        stmt = stmt.where(Restaurant.price_band <= max_price_band)
    restaurants = list(db.scalars(stmt))

    query_tokens = _tokens(query or "")
    results: list[dict] = []
    for restaurant in restaurants:
        distance = haversine_km(ctx.lat, ctx.lng, restaurant.lat, restaurant.lng)
        compatible: list[Dish] = []
        for dish in restaurant.dishes:
            ok, _ = diet_allows(ctx.diet, dish)
            if not ok:
                continue
            check = check_dish(dish, ctx.diet, ctx.allergens)
            if not check.allowed:
                continue
            if query_tokens and not dish_matches_query(dish, query_tokens):
                continue
            if max_price is not None and dish.price > max_price:
                continue
            if min_spice is not None and dish.spice_level < min_spice:
                continue
            if max_spice is not None and dish.spice_level > max_spice:
                continue
            if jain_only and not dish.jain_friendly:
                continue
            if veg_only and dish.veg_type != "veg":
                continue
            compatible.append(dish)

        # Text query may also target the restaurant itself (name / cuisine).
        if query_tokens and not compatible:
            hay = f"{restaurant.name} {restaurant.cuisine}".lower()
            if not any(tok in hay for tok in query_tokens):
                continue
            compatible = [
                d for d in restaurant.dishes if check_dish(d, ctx.diet, ctx.allergens).allowed
            ]

        if not compatible:
            continue

        eta = cart_eta_minutes([d.prep_minutes for d in compatible], distance)
        if max_eta_minutes is not None and eta > max_eta_minutes:
            continue

        item = restaurant_public(restaurant, ctx, compatible)
        if include_dishes:
            ranked = sorted(compatible, key=lambda d: (-d.rating, d.price))[:max_dishes]
            item["matching_dishes"] = [dish_public(d, ctx, distance) for d in ranked]
        results.append(item)

    results.sort(key=lambda r: (r["eta_minutes"], -r["rating"]))
    return results[:limit]


def get_menu(db: Session, ctx, restaurant_id: str) -> dict:
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise LookupError(f"restaurant {restaurant_id} not found")
    distance = haversine_km(ctx.lat, ctx.lng, restaurant.lat, restaurant.lng)
    dishes = sorted(restaurant.dishes, key=lambda d: (d.price, d.name))
    public = restaurant_public(restaurant, ctx, dishes)
    public["dishes"] = [dish_public(d, ctx, distance) for d in dishes]
    public["total_dishes"] = len(dishes)
    public["compatible_dishes"] = sum(1 for d in public["dishes"] if d["compatible"])
    return public


def get_dishes(db: Session, dish_ids: list[str]) -> dict[str, Dish]:
    if not dish_ids:
        return {}
    rows = db.scalars(select(Dish).where(Dish.id.in_(dish_ids))).all()
    return {d.id: d for d in rows}


def dish_detail(db: Session, ctx, dish_id: str) -> dict:
    dish = db.get(Dish, dish_id)
    if dish is None:
        raise LookupError(f"dish {dish_id} not found")
    distance = haversine_km(ctx.lat, ctx.lng, dish.restaurant.lat, dish.restaurant.lng)
    payload = dish_public(dish, ctx, distance)
    payload["restaurant"] = restaurant_public(dish.restaurant, ctx)
    return payload


# ---------------------------------------------------------------------------
# Flat dish search: used for MENU_EXPLORATION, ATTRIBUTE_FILTER_SEARCH,
# DISH_SEARCH and mood recommendations. One query, one response shape.
# ---------------------------------------------------------------------------

DISH_SORTS = ("rating", "price", "spice", "eta")


def search_dishes(
    db: Session,
    ctx,
    *,
    query: str | None = None,
    query_any: list[str] | None = None,
    cuisine: str | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    max_price: float | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    veg_only: bool = False,
    jain_only: bool = False,
    city: str | None = None,
    only_open: bool = True,
    include_blocked: bool = False,
    sort: str = "rating",
    limit: int = 12,
    offset: int = 0,
) -> list[dict]:
    """Search dishes across every open restaurant in the city.

    Diet and allergen rules are applied to every candidate. `include_blocked=True`
    additionally returns the dishes that were rejected (with the reason) so the
    agent can explain *why* a requested dish is not available - it must never be
    used to present them as options.
    """
    city = city or ctx.city
    stmt = select(Restaurant).where(Restaurant.city.ilike(city))
    if only_open:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(f"%{cuisine}%"))
    restaurants = list(db.scalars(stmt))

    query_tokens = _tokens(query or "")
    any_tokens = [t for t in (query_any or []) if t]
    results: list[dict] = []
    for restaurant in restaurants:
        distance = haversine_km(ctx.lat, ctx.lng, restaurant.lat, restaurant.lng)
        for dish in restaurant.dishes:
            if query_tokens and not dish_matches_query(dish, query_tokens):
                continue
            if any_tokens and not any(dish_matches_query(dish, _tokens(term)) for term in any_tokens):
                continue
            if max_price is not None and dish.price > max_price:
                continue
            if min_spice is not None and dish.spice_level < min_spice:
                continue
            if max_spice is not None and dish.spice_level > max_spice:
                continue
            if min_rating is not None and dish.rating < min_rating:
                continue
            if veg_only and dish.veg_type != "veg":
                continue
            if jain_only and (not dish.jain_friendly or dish.veg_type != "veg"):
                continue
            eta = delivery_eta_minutes(dish.prep_minutes, distance)
            if max_eta_minutes is not None and eta > max_eta_minutes:
                continue
            check = check_dish(dish, ctx.diet, ctx.allergens)
            if not check.allowed and not include_blocked:
                continue
            payload = dish_public(dish, ctx, distance)
            payload["eta_minutes"] = eta
            payload["restaurant"] = {
                "id": restaurant.id,
                "name": restaurant.name,
                "cuisine": restaurant.cuisine,
                "rating": restaurant.rating,
                "price_band": restaurant.price_band,
                "eta_minutes": eta,
            }
            results.append(payload)

    sort_key = {
        "rating": lambda d: (-d["rating"], d["price"]),
        "price": lambda d: (d["price"], -d["rating"]),
        "spice": lambda d: (-d["spice_level"], -d["rating"], d["price"]),
        "eta": lambda d: (d["eta_minutes"], -d["rating"]),
    }.get(sort, None)
    if sort_key is not None:
        results.sort(key=sort_key)
    start = max(0, int(offset or 0))
    return results[start:start + max(1, int(limit or 12))]


# ---------------------------------------------------------------------------
# Restaurant name lookup (identity, not availability).
# Restaurant lookup and menu filtering are separate steps: this returns the
# restaurant even when it has zero compatible dishes, so the caller can say
# "I found it, but nothing on its menu fits your profile" instead of "not found".
# ---------------------------------------------------------------------------

def find_restaurants_by_name(
    db: Session,
    ctx,
    query: str,
    *,
    city: str | None = None,
    limit: int = 5,
) -> list[dict]:
    import difflib
    import re as _re

    q = _re.sub(r"[^a-z0-9 ]+", " ", (query or "").lower()).strip()
    if not q:
        return []
    stmt = select(Restaurant)
    if city:
        stmt = stmt.where(Restaurant.city.ilike(city))
    restaurants = list(db.scalars(stmt))

    scored: list[tuple[float, Restaurant]] = []
    q_words = [w for w in q.split() if w]
    for restaurant in restaurants:
        name = restaurant.name.lower()
        words = _re.findall(r"[a-z0-9]+", name)
        stem = " ".join(w for w in words if not w.isdigit()) or name
        if q == name:
            score = 1.0
        elif q in name or stem == q:
            score = 0.96
        else:
            score = max(
                difflib.SequenceMatcher(None, q, stem).ratio(),
                difflib.SequenceMatcher(None, q, name).ratio(),
                sum(1 for w in q_words if w in words) / max(1, len(q_words)) * 0.9,
            )
        if score >= 0.70:
            scored.append((score, restaurant))

    scored.sort(key=lambda pair: (-pair[0], pair[1].name))
    out: list[dict] = []
    for score, restaurant in scored[:limit]:
        payload = restaurant_public(restaurant, ctx)
        payload["match_score"] = round(score, 3)
        out.append(payload)
    return out
