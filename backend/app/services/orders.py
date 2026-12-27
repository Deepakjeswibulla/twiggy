"""Order previews (confirmation security), placement, lifecycle simulator, tracking, cancellation."""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import settings
from ..geo import cart_eta_minutes, haversine_km
from ..models import (
    CartItem,
    Order,
    OrderEvent,
    OrderPreview,
    Restaurant,
    utcnow,
)
from ..safety import budget_check, check_dish, restaurant_accepting_orders
from .cart import cart_hash, cart_view
from .common import UserContext, get_or_create_cart

LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
NEXT_STATUS = {
    "PLACED": "ACCEPTED",
    "ACCEPTED": "PREPARING",
    "PREPARING": "OUT_FOR_DELIVERY",
    "OUT_FOR_DELIVERY": "DELIVERED",
}
CANCELLABLE = {"PLACED", "ACCEPTED", "PREPARING"}

# seconds spent in each state before the next transition (scaled by ORDER_SIM_SPEED)
STATE_SECONDS = {
    "PLACED": settings.sim_accept_seconds,
    "ACCEPTED": settings.sim_prepare_seconds,
    "PREPARING": settings.sim_dispatch_seconds,
    "OUT_FOR_DELIVERY": settings.sim_deliver_seconds,
}


class OrderError(Exception):
    def __init__(self, code: str, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _step_seconds(status: str) -> int:
    speed = settings.sim_speed if settings.sim_speed > 0 else 1.0
    return max(1, int(STATE_SECONDS.get(status, 30) / speed))


# ------------------------------------------------------------------------ preview

def preview_order(db: Session, ctx: UserContext) -> dict:
    """Build a complete order preview (one per restaurant group) with a single-use confirmation id."""
    cart = get_or_create_cart(db, ctx.user_id)
    if not cart.items:
        raise OrderError("empty_cart", "Your cart is empty - add a dish before previewing an order.")

    view = cart_view(db, ctx)
    groups = view["groups"]
    if not groups:
        raise OrderError("empty_cart", "Your cart is empty - add a dish before previewing an order.")

    for group in groups:
        if not group["is_open"]:
            raise OrderError(
                "restaurant_closed",
                f"{group['restaurant']['name']} is currently closed and cannot accept orders.",
            )

    violations: list[dict] = []
    for item in cart.items:
        check = check_dish(item.dish, ctx.diet, ctx.allergens)
        if not check.allowed:
            violations.append({"dish_id": item.dish_id, "name": item.dish.name, "reasons": check.reasons})
    if violations:
        raise OrderError(
            "constraint_violation",
            "Some items in your cart no longer meet your dietary or allergen requirements.",
            details={"violations": violations},
        )

    eta = max(group["eta_minutes"] for group in groups)
    distance = max(group["distance_km"] for group in groups)
    slowest = max(groups, key=lambda g: g["eta_minutes"])
    budget_status, budget_note = budget_check(view["total"], ctx.budget)
    needs_extra = view["total"] > settings.high_value_threshold

    confirmation_id = "cfm_" + secrets.token_urlsafe(24)
    now = utcnow()
    expires_at = now + timedelta(seconds=settings.preview_ttl_seconds)
    payload = {
        "groups": [
            {
                "restaurant_id": g["restaurant"]["id"],
                "restaurant_name": g["restaurant"]["name"],
                "items": g["items"],
                "subtotal": g["subtotal"],
                "eta_minutes": g["eta_minutes"],
            }
            for g in groups
        ],
        "subtotal": view["subtotal"],
        "delivery_fee": view["delivery_fee"],
        "total": view["total"],
        "eta_minutes": eta,
        "distance_km": round(distance, 2),
        "budget_status": budget_status,
    }
    preview = OrderPreview(
        confirmation_id=confirmation_id,
        user_id=ctx.user_id,
        cart_id=cart.id,
        cart_version=cart.version,
        cart_hash=cart_hash(cart),
        restaurant_id=groups[0]["restaurant"]["id"],
        total=view["total"],
        payload=json.dumps(payload),
        created_at=now,
        expires_at=expires_at,
    )
    db.add(preview)
    db.commit()

    warnings = list(view["warnings"])
    if needs_extra:
        warnings.append(
            f"Order total Rs {view['total']:.0f} is above Rs {settings.high_value_threshold:.0f}: "
            "place_order needs extra_confirmation=true."
        )
    if len(groups) > 1:
        warnings.append(
            f"This checkout covers {len(groups)} restaurants. Confirming places one order per restaurant; "
            "each has its own delivery time and its own order id."
        )

    single = groups[0] if len(groups) == 1 else None
    if single:
        restaurant_public = {
            "id": single["restaurant"]["id"],
            "name": single["restaurant"]["name"],
            "cuisine": single["restaurant"]["cuisine"],
            "rating": single["restaurant"]["rating"],
            "city": single["restaurant"]["city"],
            "open_hours": single["restaurant"]["open_hours"],
        }
    else:
        restaurant_public = {
            "id": None,
            "name": f"{len(groups)} restaurants",
            "cuisine": None,
            "rating": None,
            "city": ctx.city,
            "open_hours": None,
            "multi": True,
        }

    return {
        "confirmation_id": confirmation_id,
        "expires_at": expires_at.isoformat(),
        "expires_in_seconds": settings.preview_ttl_seconds,
        "cart_version": cart.version,
        "cart_hash": preview.cart_hash,
        "restaurant": restaurant_public,
        "restaurant_count": len(groups),
        "groups": [
            {
                "restaurant": g["restaurant"],
                "items": g["items"],
                "item_count": g["item_count"],
                "subtotal": g["subtotal"],
                "eta_minutes": g["eta_minutes"],
                "distance_km": g["distance_km"],
            }
            for g in groups
        ],
        "items": view["items"],
        "item_count": view["item_count"],
        "pricing": {
            "subtotal": view["subtotal"],
            "delivery_fee": view["delivery_fee"],
            "total": view["total"],
            "note": "Dish prices only. The dataset defines no delivery charge, discount or packaging fee.",
        },
        "delivery": {
            "distance_km": round(distance, 2),
            "travel_minutes": slowest["eta_minutes"] - slowest["prep_minutes"],
            "prep_minutes": slowest["prep_minutes"],
            "eta_minutes": eta,
            "address": ctx.address,
            "city": ctx.city,
            "per_restaurant": [
                {"restaurant_id": g["restaurant"]["id"], "restaurant_name": g["restaurant"]["name"],
                 "eta_minutes": g["eta_minutes"], "distance_km": g["distance_km"]}
                for g in groups
            ],
            "note": (
                "Each restaurant is a separate delivery with its own arrival time."
                if len(groups) > 1 else None
            ),
        },
        "constraints": {
            "diet": ctx.diet,
            "allergens": ctx.allergens,
            "diet_ok": True,
            "allergen_ok": True,
            "budget": ctx.budget,
            "budget_status": budget_status,
            "budget_note": budget_note,
        },
        "needs_extra_confirmation": needs_extra,
        "high_value_threshold": settings.high_value_threshold,
        "warnings": warnings,
        "status": "preview_ready",
    }


# ------------------------------------------------------------------- place order

def place_order(db: Session, ctx: UserContext, confirmation_id: str, extra_confirmation: bool = False) -> dict:
    """Place an order (one order per restaurant group). Every check is repeated here, in backend code.

    The whole checkout is one database transaction: either every restaurant order
    is created or none is.
    """
    if not confirmation_id or not str(confirmation_id).startswith("cfm_"):
        raise OrderError("invalid_confirmation", "A valid confirmation_id from preview_order is required.")
    preview = db.scalars(
        select(OrderPreview).where(OrderPreview.confirmation_id == confirmation_id)
    ).one_or_none()
    if preview is None:
        raise OrderError("confirmation_not_found", "Confirmation id not found. Run preview_order first.")
    if preview.user_id != ctx.user_id:
        raise OrderError("forbidden", "This confirmation id belongs to a different user.")
    now = utcnow()
    if preview.used_at is not None:
        raise OrderError("confirmation_used", "This confirmation id has already been used.")
    if _aware(preview.expires_at) <= now:
        raise OrderError("confirmation_expired", "This confirmation id has expired. Generate a new preview.")

    cart = get_or_create_cart(db, ctx.user_id)
    if not cart.items:
        raise OrderError("empty_cart", "Your cart is empty.")
    if preview.cart_version != cart.version or preview.cart_hash != cart_hash(cart):
        raise OrderError(
            "cart_changed",
            "Your cart changed after this preview was generated. Request a new preview and confirm again.",
        )

    view = cart_view(db, ctx)
    groups = view["groups"]
    for group in groups:
        if not group["is_open"]:
            raise OrderError(
                "restaurant_closed",
                f"{group['restaurant']['name']} is currently closed and cannot accept orders.",
            )

    for item in cart.items:
        check = check_dish(item.dish, ctx.diet, ctx.allergens)
        if not check.allowed:
            raise OrderError(
                "constraint_violation",
                f"'{item.dish.name}' violates your constraints: {'; '.join(check.reasons)}",
            )

    if view["total"] > settings.high_value_threshold and not extra_confirmation:
        raise OrderError(
            "extra_confirmation_required",
            f"Order total Rs {view['total']:.0f} exceeds Rs {settings.high_value_threshold:.0f}. "
            "Ask the user for explicit confirmation of this amount, then call place_order again "
            "with extra_confirmation=true.",
            details={"total": view["total"], "threshold": settings.high_value_threshold},
        )

    # Single-use claim: atomic, so two concurrent placements cannot both succeed.
    claimed = db.execute(
        update(OrderPreview)
        .where(OrderPreview.id == preview.id, OrderPreview.used_at.is_(None))
        .values(used_at=now)
    ).rowcount
    if claimed != 1:
        db.rollback()
        raise OrderError("confirmation_used", "This confirmation id has already been used.")

    checkout_id = "chk_" + secrets.token_urlsafe(9)
    created: list[Order] = []
    for index, group in enumerate(groups):
        order = Order(
            user_id=ctx.user_id,
            restaurant_id=group["restaurant"]["id"],
            status="PLACED",
            items=json.dumps(group["items"]),
            subtotal=group["subtotal"],
            delivery_fee=0.0,
            total=group["subtotal"],
            eta_minutes=group["eta_minutes"],
            confirmation_id=confirmation_id,
            checkout_id=checkout_id,
            group_index=index,
            address=ctx.address,
            created_at=now,
            next_transition_at=now + timedelta(seconds=_step_seconds("PLACED")),
        )
        db.add(order)
        db.flush()
        db.add(
            OrderEvent(
                order_id=order.id,
                status="PLACED",
                note=(
                    "Order placed by customer"
                    if len(groups) == 1
                    else f"Order placed by customer (restaurant {index + 1} of {len(groups)} in checkout {checkout_id})"
                ),
                at=now,
            )
        )
        created.append(order)

    # empty the cart in the same transaction
    for item in list(cart.items):
        db.delete(item)
    cart.items.clear()
    cart.restaurant_id = None
    cart.version = (cart.version or 0) + 1
    db.commit()
    for order in created:
        db.refresh(order)

    if len(created) == 1:
        payload = order_public(db, created[0], ctx)
        payload["restaurant_count"] = 1
        return payload

    orders_public = [order_public(db, order, ctx) for order in created]
    return {
        "checkout_id": checkout_id,
        "multi_restaurant": True,
        "restaurant_count": len(created),
        "order_id": orders_public[0]["order_id"],
        "status": "PLACED",
        "orders": orders_public,
        "restaurants": [
            {"order_id": o["order_id"], "restaurant": o["restaurant"], "total": o["total"],
             "eta_minutes": o["eta_minutes"]}
            for o in orders_public
        ],
        "subtotal": round(sum(o["subtotal"] for o in orders_public), 2),
        "total": round(sum(o["total"] for o in orders_public), 2),
        "eta_minutes": max(o["eta_minutes"] for o in orders_public),
        "created_at": orders_public[0]["created_at"],
    }


def track_checkout(db: Session, ctx: UserContext, checkout_id: str) -> dict:
    """All restaurant orders of one checkout, with their individual lifecycles."""
    advance_due_orders(db)
    orders = db.scalars(
        select(Order).where(Order.user_id == ctx.user_id, Order.checkout_id == checkout_id)
        .order_by(Order.group_index, Order.id)
    ).all()
    if not orders:
        raise OrderError("checkout_not_found", f"checkout {checkout_id} not found")
    payloads = [order_public(db, order, ctx) for order in orders]
    return {
        "checkout_id": checkout_id,
        "order_count": len(payloads),
        "orders": payloads,
        "total": round(sum(o["total"] for o in payloads), 2),
        "eta_minutes": max(o["eta_minutes"] for o in payloads),
        "status": "DELIVERED" if all(o["status"] == "DELIVERED" for o in payloads) else
                  ("CANCELLED" if all(o["status"] == "CANCELLED" for o in payloads) else "IN_PROGRESS"),
    }


# --------------------------------------------------------------- simulator worker

def advance_due_orders(db: Session, now: datetime | None = None) -> int:
    """Advance every order whose persisted next_transition_at has passed.

    Called by the background worker AND lazily on read, so the lifecycle survives
    backend restarts: state is derived from timestamps stored in the database.
    """
    now = now or utcnow()
    moved = 0
    due = db.scalars(
        select(Order).where(
            Order.next_transition_at.is_not(None),
            Order.next_transition_at <= now,
            Order.status.in_(["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"]),
        )
    ).all()
    for order in due:
        guard = 0
        while (
            order.status in NEXT_STATUS
            and order.next_transition_at is not None
            and _aware(order.next_transition_at) <= now
            and guard < 6
        ):
            guard += 1
            new_status = NEXT_STATUS[order.status]
            order.status = new_status
            field = {
                "ACCEPTED": "accepted_at",
                "PREPARING": "preparing_at",
                "OUT_FOR_DELIVERY": "out_for_delivery_at",
                "DELIVERED": "delivered_at",
            }[new_status]
            setattr(order, field, now)
            db.add(OrderEvent(order_id=order.id, status=new_status, note="Simulated status update", at=now))
            if new_status == "DELIVERED":
                order.next_transition_at = None
            else:
                order.next_transition_at = now + timedelta(seconds=_step_seconds(new_status))
            moved += 1
    if moved:
        db.commit()
    return moved


# ------------------------------------------------------------------------- reading

def order_public(db: Session, order: Order, ctx: UserContext | None = None) -> dict:
    restaurant = db.get(Restaurant, order.restaurant_id)
    events = db.scalars(
        select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.at, OrderEvent.id)
    ).all()
    now = utcnow()
    created = _aware(order.created_at)
    eta_at = created + timedelta(minutes=order.eta_minutes) if created else None
    remaining = None
    if eta_at is not None and order.status not in ("DELIVERED", "CANCELLED"):
        remaining = max(0, int((eta_at - now).total_seconds() // 60))
    return {
        "order_id": order.id,
        "checkout_id": getattr(order, "checkout_id", None),
        "group_index": getattr(order, "group_index", 0),
        "status": order.status,
        "restaurant": (
            {"id": restaurant.id, "name": restaurant.name, "city": restaurant.city, "cuisine": restaurant.cuisine}
            if restaurant
            else None
        ),
        "items": json.loads(order.items),
        "subtotal": order.subtotal,
        "delivery_fee": order.delivery_fee,
        "total": order.total,
        "eta_minutes": order.eta_minutes,
        "estimated_arrival": eta_at.isoformat() if eta_at else None,
        "minutes_remaining": remaining,
        "address": order.address,
        "created_at": _aware(order.created_at).isoformat() if order.created_at else None,
        "timeline": [
            {"status": e.status, "at": _aware(e.at).isoformat(), "note": e.note} for e in events
        ],
        "next_status": NEXT_STATUS.get(order.status),
        "can_cancel": order.status in CANCELLABLE,
        "lifecycle": LIFECYCLE,
    }


def track_order(db: Session, ctx: UserContext, order_id: int) -> dict:
    advance_due_orders(db)
    order = db.get(Order, order_id)
    if order is None or order.user_id != ctx.user_id:
        # do not reveal whether another user's order exists
        raise OrderError("order_not_found", f"order {order_id} not found")
    return order_public(db, order, ctx)


def list_orders(db: Session, ctx: UserContext, limit: int = 20) -> list[dict]:
    advance_due_orders(db)
    orders = db.scalars(
        select(Order).where(Order.user_id == ctx.user_id).order_by(Order.id.desc()).limit(limit)
    ).all()
    return [order_public(db, o, ctx) for o in orders]


def cancel_order(db: Session, ctx: UserContext, order_id: int, reason: str | None = None) -> dict:
    advance_due_orders(db)
    order = db.get(Order, order_id)
    if order is None or order.user_id != ctx.user_id:
        raise OrderError("order_not_found", f"order {order_id} not found")
    if order.status not in CANCELLABLE:
        raise OrderError(
            "cannot_cancel",
            f"Order is {order.status} and can no longer be cancelled.",
            details={"status": order.status, "cancellable_states": sorted(CANCELLABLE)},
        )
    now = utcnow()
    order.status = "CANCELLED"
    order.cancelled_at = now
    order.cancel_reason = (reason or "Cancelled by customer")[:250]
    order.next_transition_at = None
    db.add(OrderEvent(order_id=order.id, status="CANCELLED", note=order.cancel_reason, at=now))
    db.commit()
    db.refresh(order)
    return order_public(db, order, ctx)


def latest_order(db: Session, ctx: UserContext) -> dict | None:
    orders = list_orders(db, ctx, limit=1)
    return orders[0] if orders else None
