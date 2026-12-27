"""Cart management.

A cart belongs to one user and may hold dishes from **several restaurants**. The
cart is grouped by restaurant: each group is a separate delivery with its own
subtotal and ETA, and checkout places one order per group (see services/orders).

The single-restaurant response shape is preserved: when a cart holds one
restaurant the top-level `restaurant`, `eta_minutes` and `distance_km` keys are
that restaurant's, exactly as before. `groups` is always present.
"""
from __future__ import annotations

import hashlib
import json

from sqlalchemy.orm import Session

from ..config import settings
from ..geo import cart_eta_minutes, haversine_km
from ..models import Cart, CartItem, Dish, Restaurant
from ..safety import budget_check, check_dish, restaurant_accepting_orders
from .common import UserContext, get_or_create_cart

MAX_QTY_PER_ITEM = 20


class CartError(Exception):
    def __init__(self, code: str, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def cart_hash(cart: Cart) -> str:
    """Stable fingerprint of the cart contents (items, quantities and prices)."""
    payload = {
        "items": sorted(
            [it.dish_id, int(it.quantity), round(float(it.dish.price), 2)] for it in cart.items
        ),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _bump(cart: Cart) -> None:
    cart.version = (cart.version or 0) + 1


def _item_public(item: CartItem) -> dict:
    return {
        "dish_id": item.dish.id,
        "name": item.dish.name,
        "quantity": item.quantity,
        "unit_price": round(item.dish.price, 2),
        "line_total": round(item.dish.price * item.quantity, 2),
        "veg_type": item.dish.veg_type,
        "spice_level": item.dish.spice_level,
        "allergens": json.loads(item.dish.allergens or "[]"),
        "prep_minutes": item.dish.prep_minutes,
        "restaurant_id": item.dish.restaurant_id,
        "restaurant_name": item.dish.restaurant.name if item.dish.restaurant else None,
    }


def group_cart(db: Session, ctx: UserContext, items: list[CartItem]) -> list[dict]:
    """Group cart items by restaurant, with per-restaurant subtotal and ETA."""
    by_restaurant: dict[str, list[CartItem]] = {}
    for item in items:
        by_restaurant.setdefault(item.dish.restaurant_id, []).append(item)

    groups: list[dict] = []
    for restaurant_id, group_items in by_restaurant.items():
        restaurant = db.get(Restaurant, restaurant_id)
        if restaurant is None:
            continue
        distance = haversine_km(ctx.lat, ctx.lng, restaurant.lat, restaurant.lng)
        prep = [it.dish.prep_minutes for it in group_items] or [15]
        groups.append(
            {
                "restaurant": {
                    "id": restaurant.id,
                    "name": restaurant.name,
                    "cuisine": restaurant.cuisine,
                    "rating": restaurant.rating,
                    "is_open": bool(restaurant.is_open),
                    "open_hours": restaurant.open_hours,
                    "city": restaurant.city,
                },
                "items": [_item_public(it) for it in sorted(group_items, key=lambda i: i.dish_id)],
                "item_count": sum(it.quantity for it in group_items),
                "subtotal": round(sum(it.dish.price * it.quantity for it in group_items), 2),
                "distance_km": round(distance, 2),
                "prep_minutes": max(prep),
                "eta_minutes": cart_eta_minutes(prep, distance),
                "is_open": bool(restaurant.is_open),
            }
        )
    groups.sort(key=lambda g: (g["eta_minutes"], g["restaurant"]["name"]))
    return groups


def cart_view(db: Session, ctx: UserContext) -> dict:
    cart = get_or_create_cart(db, ctx.user_id)
    items = sorted(cart.items, key=lambda i: i.dish_id)
    groups = group_cart(db, ctx, items)

    subtotal = round(sum(it.dish.price * it.quantity for it in items), 2)
    delivery_fee = round(settings.delivery_fee, 2) if items else 0.0
    total = round(subtotal + delivery_fee, 2)
    budget_status, budget_note = budget_check(total, ctx.budget) if items else ("ok", None)

    # a single-restaurant cart keeps the old top-level keys; a multi-restaurant cart
    # reports the last delivery to arrive (the slowest group) as the overall ETA
    single = groups[0] if len(groups) == 1 else None
    eta = max((g["eta_minutes"] for g in groups), default=None)
    distance = max((g["distance_km"] for g in groups), default=None)

    warnings: list[str] = []
    if items:
        warnings.append(
            "Totals include dish prices only; the dataset has no delivery charge or platform fee."
        )
        if len(groups) > 1:
            warnings.append(
                "Items come from different restaurants: each restaurant is a separate delivery with its own "
                "arrival time, and checkout places one order per restaurant."
            )
        if budget_note:
            warnings.append(budget_note)
    for group in groups:
        if not group["is_open"]:
            warnings.append(f"{group['restaurant']['name']} is currently closed and cannot accept orders.")

    return {
        "cart_id": cart.id,
        "version": cart.version,
        "cart_hash": cart_hash(cart),
        "restaurant": single["restaurant"] if single else None,
        "restaurant_count": len(groups),
        "groups": groups,
        "items": [_item_public(it) for it in items],
        "item_count": sum(it.quantity for it in items),
        "subtotal": subtotal,
        "delivery_fee": delivery_fee,
        "total": total,
        "distance_km": distance,
        "eta_minutes": eta,
        "budget": ctx.budget,
        "budget_status": budget_status,
        "warnings": warnings,
    }


def add_item(db: Session, ctx: UserContext, dish_id: str, quantity: int = 1) -> dict:
    """Validate then add. Diet, allergen and availability rules are enforced here.

    Dishes from different restaurants are allowed: the cart is grouped per
    restaurant (see group_cart) and checkout creates one order per group.
    """
    if quantity is None:
        quantity = 1
    if not isinstance(quantity, int) or quantity < 1 or quantity > MAX_QTY_PER_ITEM:
        raise CartError("invalid_quantity", f"quantity must be between 1 and {MAX_QTY_PER_ITEM}")
    dish = db.get(Dish, dish_id)
    if dish is None:
        raise CartError("dish_not_found", f"dish {dish_id} does not exist")

    restaurant = db.get(Restaurant, dish.restaurant_id)
    accepting, reason = restaurant_accepting_orders(restaurant)
    if not accepting:
        raise CartError("restaurant_closed", f"{restaurant.name} cannot accept orders: {reason}")

    check = check_dish(dish, ctx.diet, ctx.allergens)
    if not check.allowed:
        raise CartError(
            "constraint_violation",
            f"'{dish.name}' cannot be added: {'; '.join(check.reasons)}",
            details={"dish_id": dish.id, "reasons": check.reasons},
        )

    cart = get_or_create_cart(db, ctx.user_id)
    existing = next((it for it in cart.items if it.dish_id == dish.id), None)
    new_qty = (existing.quantity if existing else 0) + quantity
    if new_qty > MAX_QTY_PER_ITEM:
        raise CartError("invalid_quantity", f"maximum {MAX_QTY_PER_ITEM} units of one dish per order")
    if existing:
        existing.quantity = new_qty
    else:
        cart.items.append(CartItem(dish_id=dish.id, quantity=quantity))
    # kept for backward compatibility: the restaurant of the most recent addition
    cart.restaurant_id = dish.restaurant_id
    _bump(cart)
    db.commit()
    view = cart_view(db, ctx)
    view["added"] = {
        "dish_id": dish.id,
        "name": dish.name,
        "quantity": quantity,
        "line_total": round(dish.price * quantity, 2),
        "restaurant_id": dish.restaurant_id,
        "restaurant_name": restaurant.name,
    }
    return view


def update_quantity(db: Session, ctx: UserContext, dish_id: str, quantity: int) -> dict:
    """Set an item's quantity (quantity=0 removes the line item)."""
    cart = get_or_create_cart(db, ctx.user_id)
    item = next((it for it in cart.items if it.dish_id == dish_id), None)
    if item is None:
        raise CartError("not_in_cart", f"dish {dish_id} is not in your cart")
    if not isinstance(quantity, int) or quantity < 0 or quantity > MAX_QTY_PER_ITEM:
        raise CartError("invalid_quantity", f"quantity must be between 0 and {MAX_QTY_PER_ITEM}")
    if quantity == 0:
        return remove_item(db, ctx, dish_id)
    # revalidate before letting the quantity change
    check = check_dish(item.dish, ctx.diet, ctx.allergens)
    if not check.allowed:
        raise CartError("constraint_violation", f"'{item.dish.name}' is not allowed: {'; '.join(check.reasons)}")
    item.quantity = quantity
    _bump(cart)
    db.commit()
    return cart_view(db, ctx)


def decrement_quantity(db: Session, ctx: UserContext, dish_id: str, by: int = 1) -> dict:
    """Remove `by` units of one dish; the line item goes only when nothing is left.

    This is the difference between "remove one from it" (decrement) and
    "remove it" (remove the whole line item).
    """
    cart = get_or_create_cart(db, ctx.user_id)
    item = next((it for it in cart.items if it.dish_id == dish_id), None)
    if item is None:
        raise CartError("not_in_cart", f"dish {dish_id} is not in your cart")
    if not isinstance(by, int) or by < 1:
        raise CartError("invalid_quantity", "the amount to remove must be at least 1")
    remaining = item.quantity - by
    if remaining <= 0:
        return remove_item(db, ctx, dish_id)
    item.quantity = remaining
    _bump(cart)
    db.commit()
    return cart_view(db, ctx)


def remove_item(db: Session, ctx: UserContext, dish_id: str) -> dict:
    cart = get_or_create_cart(db, ctx.user_id)
    item = next((it for it in cart.items if it.dish_id == dish_id), None)
    if item is None:
        raise CartError("not_in_cart", f"dish {dish_id} is not in your cart")
    cart.items.remove(item)
    db.delete(item)
    if not cart.items:
        cart.restaurant_id = None
    _bump(cart)
    db.commit()
    return cart_view(db, ctx)


def clear_cart(db: Session, ctx: UserContext) -> dict:
    cart = get_or_create_cart(db, ctx.user_id)
    for item in list(cart.items):
        db.delete(item)
    cart.items.clear()
    cart.restaurant_id = None
    _bump(cart)
    db.commit()
    return cart_view(db, ctx)


def snapshot(cart_view_data: dict) -> list[dict]:
    """A compact, restorable snapshot of the cart contents (used for undo)."""
    return [
        {"dish_id": item["dish_id"], "quantity": item["quantity"], "name": item["name"]}
        for item in cart_view_data.get("items", [])
    ]


def restore_snapshot(db: Session, ctx: UserContext, snap: list[dict]) -> dict:
    """Bring the cart back to a previous snapshot (used to undo a wrong addition)."""
    current = cart_view(db, ctx)
    wanted = {entry["dish_id"]: int(entry["quantity"]) for entry in snap}
    for item in list(current["items"]):
        if item["dish_id"] not in wanted:
            remove_item(db, ctx, item["dish_id"])
    for dish_id, quantity in wanted.items():
        now = cart_view(db, ctx)
        present = next((i for i in now["items"] if i["dish_id"] == dish_id), None)
        if present is None:
            add_item(db, ctx, dish_id, quantity)
        elif present["quantity"] != quantity:
            update_quantity(db, ctx, dish_id, quantity)
    return cart_view(db, ctx)
