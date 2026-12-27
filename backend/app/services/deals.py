"""GENIE SMART DEALS - deterministic, explainable value optimizer.

Given a reference dish (or every item of the cart), find dishes the user is
allowed to eat that are the same dish cheaper, a similar dish cheaper, or better
value per piece. Nothing is invented: quantity is only compared when it appears
explicitly in the dish name, and savings are stated as listed dish-price
differences because the dataset has no delivery charge or discount data.

The engine never edits a cart. It returns comparison cards for the user to act on.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..geo import delivery_eta_minutes, haversine_km
from ..models import Dish, Restaurant
from ..safety import check_dish
from .catalog import dish_public, restaurant_public

_NOISE_WORDS = {"special", "house", "chef", "signature", "fresh", "hot", "new", "classic", "the", "a", "an"}
_QTY_RE = re.compile(r"(\d+)\s*(pieces?|pcs?|nos?\.?|count)\b", re.IGNORECASE)

PRIORITY_WEIGHTS = {
    "balanced": {"price": 0.40, "quality": 0.25, "speed": 0.20, "similarity": 0.15},
    "price": {"price": 0.60, "quality": 0.15, "speed": 0.10, "similarity": 0.15},
    "rating": {"price": 0.20, "quality": 0.50, "speed": 0.15, "similarity": 0.15},
    "speed": {"price": 0.25, "quality": 0.20, "speed": 0.40, "similarity": 0.15},
}


def _name_tokens(name: str) -> set[str]:
    tokens = {t for t in re.findall(r"[a-z0-9]+", (name or "").lower()) if t not in _NOISE_WORDS}
    return tokens or {t for t in re.findall(r"[a-z0-9]+", (name or "").lower())}


def name_similarity(a: str, b: str) -> float:
    ta, tb = _name_tokens(a), _name_tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def parse_quantity(name: str) -> int | None:
    """Piece count, only when the dish name states it explicitly (e.g. '6 Pieces')."""
    m = _QTY_RE.search(name or "")
    if not m:
        return None
    try:
        n = int(m.group(1))
        return n if 0 < n <= 100 else None
    except ValueError:
        return None


@dataclass
class Candidate:
    dish: Dish
    restaurant: Restaurant
    distance_km: float
    eta_minutes: int
    similarity: float
    kind: str
    quantity: int | None
    unit_price: float
    score: float = 0.0
    reasons: list | None = None
    caveats: list | None = None


def _score(ref: Dish, ref_eta: int, cand: Candidate, weights: dict[str, float]) -> tuple[float, list[str], list[str]]:
    reasons: list[str] = []
    caveats: list[str] = []
    saving = max(0.0, ref.price - cand.dish.price)
    saving_pct = saving / ref.price if ref.price else 0.0
    price_component = min(1.0, saving_pct / 0.4)  # a 40% saving scores 1.0
    quality_component = (cand.dish.rating / 5.0) * 0.5 + (cand.restaurant.rating / 5.0) * 0.5
    eta_delta = cand.eta_minutes - ref_eta
    speed_component = max(0.0, min(1.0, 1.0 - eta_delta / 45.0))
    sim_component = cand.similarity

    score = (
        weights["price"] * price_component
        + weights["quality"] * quality_component
        + weights["speed"] * speed_component
        + weights["similarity"] * sim_component
    )

    if saving > 0:
        reasons.append(f"Rs {saving:.0f} cheaper ({saving_pct * 100:.0f}% less) than the current choice")
    if cand.dish.rating > ref.rating:
        reasons.append(f"higher dish rating ({cand.dish.rating} vs {ref.rating})")
    elif cand.dish.rating < ref.rating - 0.5:
        caveats.append(f"lower dish rating ({cand.dish.rating} vs {ref.rating})")
    if cand.restaurant.rating > 0:
        reasons.append(
            f"restaurant rated {cand.restaurant.rating} ({cand.restaurant.name})"
        )
    if eta_delta < 0:
        reasons.append(f"arrives about {-eta_delta} min sooner")
    elif eta_delta > 0:
        caveats.append(f"arrives about {eta_delta} min later")

    if cand.kind == "exact_match":
        reasons.append("same dish name, different restaurant")
    elif cand.kind == "similar":
        reasons.append(f"similar dish ({int(cand.similarity * 100)}% name overlap) - not the exact same item")
    elif cand.kind == "better_value":
        reasons.append(
            f"better value per piece: Rs {cand.unit_price:.1f} per piece vs Rs "
            f"{ref.price / max(1, parse_quantity(ref.name) or 1):.1f}"
        )
    if cand.quantity is None:
        caveats.append("quantity/serving size is not specified in the dataset")
    if cand.restaurant.id != ref.restaurant_id:
        caveats.append(
            "different restaurant: choosing this replaces the cart's restaurant, it is not one combined delivery"
        )
    caveats.append("comparison is on listed dish prices; no delivery fee or discount data exists in the dataset")
    return round(score, 4), reasons, caveats


def find_better_deals(
    db: Session,
    ctx,
    dish_id: str,
    *,
    priority: str = "balanced",
    limit: int = 5,
    include_other_restaurants: bool = True,
    quantity: int = 1,
    max_results_per_kind: int = 3,
) -> dict:
    """Compare one dish with compatible alternatives the user is allowed to eat."""
    ref = db.get(Dish, dish_id)
    if ref is None:
        raise LookupError(f"dish {dish_id} not found")
    ref_restaurant = db.get(Restaurant, ref.restaurant_id)
    weights = PRIORITY_WEIGHTS.get(priority, PRIORITY_WEIGHTS["balanced"])
    ref_distance = haversine_km(ctx.lat, ctx.lng, ref_restaurant.lat, ref_restaurant.lng)
    ref_eta = delivery_eta_minutes(ref.prep_minutes, ref_distance)
    ref_qty = parse_quantity(ref.name)
    ref_unit = ref.price / ref_qty if ref_qty else ref.price

    restaurants = list(
        db.scalars(select(Restaurant).where(Restaurant.city.ilike(ctx.city), Restaurant.is_open.is_(True)))
    )
    candidates: list[Candidate] = []
    for restaurant in restaurants:
        if not include_other_restaurants and restaurant.id != ref.restaurant_id:
            continue
        distance = haversine_km(ctx.lat, ctx.lng, restaurant.lat, restaurant.lng)
        for dish in restaurant.dishes:
            if dish.id == ref.id:
                continue
            if not check_dish(dish, ctx.diet, ctx.allergens).allowed:
                continue  # hard constraints: never suggested, never outranked
            sim = name_similarity(ref.name, dish.name)
            qty = parse_quantity(dish.name)
            unit = dish.price / qty if qty else dish.price
            exact = _name_tokens(ref.name) == _name_tokens(dish.name)
            if exact:
                kind = "exact_match"
            elif ref_qty and qty and sim >= 0.3 and unit < ref_unit:
                kind = "better_value"
            elif sim >= 0.5:
                kind = "similar"
            else:
                continue
            # only "better" alternatives: cheaper, or equal price with a better rating
            if dish.price > ref.price and not (kind == "better_value" and unit < ref_unit):
                continue
            if dish.price == ref.price and dish.rating <= ref.rating and delivery_eta_minutes(dish.prep_minutes, distance) >= ref_eta:
                continue
            candidates.append(
                Candidate(
                    dish=dish,
                    restaurant=restaurant,
                    distance_km=distance,
                    eta_minutes=delivery_eta_minutes(dish.prep_minutes, distance),
                    similarity=sim,
                    kind=kind,
                    quantity=qty,
                    unit_price=unit,
                )
            )

    for cand in candidates:
        cand.score, cand.reasons, cand.caveats = _score(ref, ref_eta, cand, weights)

    # per-kind ranking, then round-robin so each kind of opportunity is represented
    by_kind: dict[str, list[Candidate]] = {}
    for cand in candidates:
        by_kind.setdefault(cand.kind, []).append(cand)
    for kind in by_kind:
        by_kind[kind].sort(key=lambda c: (-c.score, c.dish.price))

    order = ["exact_match", "better_value", "similar"]
    picked: list[Candidate] = []
    for round_index in range(max_results_per_kind):
        for kind in order:
            pool = by_kind.get(kind, [])
            if round_index < len(pool):
                picked.append(pool[round_index])
    picked = picked[:limit]

    deals = []
    for cand in picked:
        saving = round(ref.price - cand.dish.price, 2)
        deals.append(
            {
                "kind": cand.kind,
                "kind_label": {
                    "exact_match": "Same dish, cheaper",
                    "similar": "Similar dish, cheaper",
                    "better_value": "Better value per piece",
                }[cand.kind],
                "dish": dish_public(cand.dish, ctx, cand.distance_km),
                "restaurant": restaurant_public(cand.restaurant, ctx),
                "price_difference_per_unit": saving,
                "price_difference_pct": round(saving / ref.price * 100, 1) if ref.price else 0.0,
                "saving_for_quantity": round(saving * quantity, 2),
                "quantity_in_cart": quantity,
                "quantity_in_name": cand.quantity,
                "quantity_note": (
                    f"Named quantity: {cand.quantity} pieces."
                    if cand.quantity
                    else "Quantity/serving size is not specified in the dataset."
                ),
                "requires_restaurant_switch": cand.restaurant.id != ref.restaurant_id,
                "score": cand.score,
                "score_breakdown": {"weights": weights, "similarity": round(cand.similarity, 3)},
                "reasons": cand.reasons,
                "caveats": cand.caveats,
            }
        )

    return {
        "reference": {
            "dish": dish_public(ref, ctx, ref_distance),
            "restaurant": restaurant_public(ref_restaurant, ctx),
            "quantity_in_cart": quantity,
            "eta_minutes": ref_eta,
            "quantity_in_name": ref_qty,
        },
        "deals": deals,
        "deal_count": len(deals),
        "priority": priority if priority in PRIORITY_WEIGHTS else "balanced",
        "comparison_basis": (
            "Listed dish prices only. The dataset has no delivery charge, discount or serving-size "
            "fields, so savings are not a final checkout total and quantity is compared only when "
            "the dish name states it."
        ),
        "hard_constraints_applied": {
            "diet": ctx.diet,
            "allergens": ctx.allergens,
            "restaurant_open": True,
            "city": ctx.city,
        },
    }


def deals_for_cart(db: Session, ctx, cart_view: dict, *, priority: str = "balanced", limit: int = 3) -> dict:
    """Smart-deals summary for the current cart: one card group per cart item."""
    groups = []
    for item in cart_view["items"][:3]:
        result = find_better_deals(
            db, ctx, item["dish_id"], priority=priority, limit=limit, quantity=item["quantity"]
        )
        groups.append(
            {
                "dish_id": item["dish_id"],
                "name": item["name"],
                "quantity": item["quantity"],
                "line_total": item["line_total"],
                "deals": result["deals"],
            }
        )
    total_possible_saving = round(
        sum(max(0.0, d["saving_for_quantity"]) for g in groups for d in g["deals"]), 2
    )
    return {
        "groups": groups,
        "potential_dish_price_saving": total_possible_saving,
        "comparison_basis": (
            "Potential saving if you replaced every suggested dish, on listed dish prices only. "
            "Alternatives from another restaurant need a restaurant switch and a fresh checkout."
        ),
    }
