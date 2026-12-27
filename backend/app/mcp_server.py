"""Twiggy MCP server (official Python MCP SDK, Streamable HTTP transport).

Mounted at /mcp inside the FastAPI app. Every tool authenticates the caller from
the `Authorization: Bearer <token>` header of the HTTP request that carries the
JSON-RPC message, and then calls exactly the same service layer as the REST API.
"""
from __future__ import annotations

import logging
from typing import Any

from mcp.server.mcpserver import Context, MCPServer

from .db import SessionLocal
from .deps import authenticate_token
from .models import User
from .services import cart as cart_service
from .services import catalog as catalog_service
from .services import deals as deals_service
from .services import orders as order_service
from .services.cart import CartError
from .services.common import UserContext
from .services.orders import OrderError

try:  # mcp 2.x
    from mcp.server.mcpserver.exceptions import ToolError  # type: ignore
except Exception:  # pragma: no cover - older SDK layout
    class ToolError(Exception):  # type: ignore
        pass

logger = logging.getLogger("twiggy.mcp")

INSTRUCTIONS = (
    "Twiggy Genie commerce server. Search restaurants and menus, manage the signed-in user's cart, "
    "preview an order, place it with the single-use confirmation id returned by preview_order, "
    "track or cancel it, and find better-value alternatives. Dietary and allergen rules are "
    "enforced by the server: a dish the profile forbids can never be added or ordered. "
    "Never place an order without showing the preview and getting the user's explicit approval."
)

mcp = MCPServer(name="twiggy-genie", instructions=INSTRUCTIONS)


# --------------------------------------------------------------------- helpers

def _bearer_token(ctx: Context) -> str:
    request = ctx.request_context.request
    headers = getattr(request, "headers", None)
    auth = headers.get("authorization") if headers is not None else None
    if not auth or not auth.lower().startswith("bearer "):
        raise ToolError(
            "Unauthorized: send the header 'Authorization: Bearer <token>'. "
            "Get a token from POST /api/eval/token or POST /api/auth/login."
        )
    return auth.split(" ", 1)[1].strip()


def _session_for(ctx: Context):
    """Open a DB session and resolve the caller from the bearer token."""
    token = _bearer_token(ctx)
    db = SessionLocal()
    try:
        user: User | None = authenticate_token(db, token)
        if user is None:
            raise ToolError("Unauthorized: invalid or expired bearer token.")
        return db, UserContext.from_user(user)
    except Exception:
        db.close()
        raise


def _fail(exc: Exception) -> ToolError:
    if isinstance(exc, (CartError, OrderError)):
        return ToolError(f"{exc.code}: {exc.message}")
    if isinstance(exc, LookupError):
        return ToolError(str(exc))
    return ToolError(str(exc))


# ----------------------------------------------------------------------- tools

@mcp.tool()
async def search_restaurants(
    ctx: Context,
    city: str | None = None,
    query: str | None = None,
    cuisine: str | None = None,
    min_rating: float | None = None,
    max_price_band: int | None = None,
    max_eta_minutes: int | None = None,
    max_price: float | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    veg_only: bool = False,
    jain_only: bool = False,
    only_open: bool = True,
    limit: int = 8,
) -> dict[str, Any]:
    """Search restaurants that can serve the signed-in user.

    Results only include dishes compatible with the user's diet and allergens.
    `query` matches dish names (e.g. "biryani", "paneer") or restaurant name/cuisine.
    `max_eta_minutes` limits delivery ETA (prep time + travel time).
    `max_price` limits the price of an individual dish. Each result carries
    distance_km, travel_minutes, eta_minutes and its matching dishes.
    """
    db, user_ctx = _session_for(ctx)
    try:
        results = catalog_service.search_restaurants(
            db,
            user_ctx,
            city=city,
            query=query,
            cuisine=cuisine,
            min_rating=min_rating,
            max_price_band=max_price_band,
            max_eta_minutes=max_eta_minutes,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            veg_only=veg_only,
            jain_only=jain_only,
            only_open=only_open,
            limit=max(1, min(limit, 25)),
        )
        return {
            "count": len(results),
            "city": city or user_ctx.city,
            "profile": {"diet": user_ctx.diet, "allergens": user_ctx.allergens},
            "restaurants": results,
        }
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def search_dishes(
    ctx: Context,
    query: str | None = None,
    query_any: list[str] | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    max_price: float | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    veg_only: bool = False,
    jain_only: bool = False,
    include_blocked: bool = False,
    sort: str = "rating",
    limit: int = 12,
    offset: int = 0,
) -> dict[str, Any]:
    """Search dishes across every open restaurant in the user's city.

    Use this for menu-wide questions ("what is spicy on the menu"), attribute
    filters ("vegetarian under Rs 300 arriving in 30 minutes") and dish-name
    searches ("chikki"). Only dishes compatible with the user's diet and allergens
    are returned. `min_spice`/`max_spice` use the dataset's 0-5 spice_level scale
    (very spicy = 5, spicy = 4+, moderately spicy = 3, mild <= 2, least spicy <= 1).
    `include_blocked=true` also returns rejected dishes with the reason (for
    explaining why something is unavailable) - never present them as options.
    `sort` is one of rating, price, spice, eta. `query_any` matches a dish when ANY
    of the given terms appears in its name (used for food categories such as sweets
    or snacks). `offset` pages through the ranked results ("show more").
    """
    db, user_ctx = _session_for(ctx)
    try:
        dishes = catalog_service.search_dishes(
            db,
            user_ctx,
            query=query,
            query_any=query_any,
            city=city,
            cuisine=cuisine,
            min_spice=min_spice,
            max_spice=max_spice,
            max_price=max_price,
            min_rating=min_rating,
            max_eta_minutes=max_eta_minutes,
            veg_only=veg_only,
            jain_only=jain_only,
            include_blocked=include_blocked,
            sort=sort if sort in catalog_service.DISH_SORTS else "rating",
            limit=max(1, min(limit, 40)),
            offset=max(0, offset),
        )
        return {
            "count": len(dishes),
            "city": city or user_ctx.city,
            "profile": {"diet": user_ctx.diet, "allergens": user_ctx.allergens},
            "dishes": dishes,
        }
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def find_restaurant(ctx: Context, query: str, city: str | None = None, limit: int = 5) -> dict[str, Any]:
    """Resolve a restaurant name (tolerating typos and partial names) to restaurant ids.

    Returns candidates with `id`, `name`, `is_open` and `compatible_dish_count`.
    A restaurant is returned even when it has no dish compatible with the user's
    diet/allergens - call get_menu to inspect its menu, and report the difference
    between "restaurant not found" and "no compatible dishes on the menu".
    """
    db, user_ctx = _session_for(ctx)
    try:
        results = catalog_service.find_restaurants_by_name(
            db, user_ctx, query, city=city or user_ctx.city, limit=max(1, min(limit, 10))
        )
        return {"query": query, "count": len(results), "restaurants": results}
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def get_menu(ctx: Context, restaurant_id: str) -> dict[str, Any]:
    """Return the full menu of a restaurant with dish ids, prices, prep times and
    per-dish compatibility for the signed-in user (veg_type, jain_friendly,
    spice_level, allergens, eta_minutes, compatible + reasons)."""
    db, user_ctx = _session_for(ctx)
    try:
        return catalog_service.get_menu(db, user_ctx, restaurant_id)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def add_to_cart(ctx: Context, dish_id: str, quantity: int = 1) -> dict[str, Any]:
    """Add a dish to the signed-in user's cart and return the updated cart.

    The server rejects the dish if it violates the user's diet or allergen profile,
    if the restaurant is closed, or if the cart already holds another restaurant's
    items. A cart is always one restaurant."""
    db, user_ctx = _session_for(ctx)
    try:
        return cart_service.add_item(db, user_ctx, dish_id, quantity)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def view_cart(ctx: Context) -> dict[str, Any]:
    """Return the signed-in user's current cart: items, quantities, subtotal,
    delivery fee, total, ETA, cart version and budget status."""
    db, user_ctx = _session_for(ctx)
    try:
        return cart_service.cart_view(db, user_ctx)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def preview_order(ctx: Context) -> dict[str, Any]:
    """Build a complete order preview for the current cart and return a single-use
    confirmation_id with an expiry. Show the preview to the user and get explicit
    approval before calling place_order with that confirmation_id."""
    db, user_ctx = _session_for(ctx)
    try:
        return order_service.preview_order(db, user_ctx)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def place_order(ctx: Context, confirmation_id: str, extra_confirmation: bool = False) -> dict[str, Any]:
    """Place the order for the cart that was previewed. Requires the confirmation_id
    returned by preview_order; it is single-use, expires, and is bound to the user and
    the exact cart contents. If the total is above Rs 2000 the user must confirm the
    amount and you must pass extra_confirmation=true."""
    db, user_ctx = _session_for(ctx)
    try:
        return order_service.place_order(db, user_ctx, confirmation_id, extra_confirmation)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def track_order(ctx: Context, order_id: int | None = None, checkout_id: str | None = None) -> dict[str, Any]:
    """Return the status and timeline of one order (order_id), or of every
    restaurant order in a multi-restaurant checkout (checkout_id)."""
    db, user_ctx = _session_for(ctx)
    try:
        if checkout_id:
            return order_service.track_checkout(db, user_ctx, checkout_id)
        if order_id is None:
            raise ToolError("Provide an order_id or a checkout_id.")
        return order_service.track_order(db, user_ctx, order_id)
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def cancel_order(ctx: Context, order_id: int, reason: str | None = None) -> dict[str, Any]:
    """Cancel one of the signed-in user's orders. Only orders that are PLACED,
    ACCEPTED or PREPARING can be cancelled."""
    db, user_ctx = _session_for(ctx)
    try:
        return order_service.cancel_order(db, user_ctx, order_id, reason)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def list_orders(ctx: Context, limit: int = 10) -> dict[str, Any]:
    """List the signed-in user's recent orders, newest first (id, status, items, total, ETA)."""
    db, user_ctx = _session_for(ctx)
    try:
        orders = order_service.list_orders(db, user_ctx, limit=max(1, min(limit, 50)))
        return {"count": len(orders), "orders": orders}
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def update_cart_item(ctx: Context, dish_id: str, quantity: int) -> dict[str, Any]:
    """Change the quantity of a dish already in the signed-in user's cart.
    quantity=0 removes it. The dish is revalidated against the user's profile."""
    db, user_ctx = _session_for(ctx)
    try:
        return cart_service.update_quantity(db, user_ctx, dish_id, quantity)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def decrement_cart_item(ctx: Context, dish_id: str, by: int = 1) -> dict[str, Any]:
    """Remove `by` units of a dish from the cart (default 1).

    Use this for "remove one from it". The line item is removed only when the
    quantity reaches zero - use remove_from_cart to drop the whole line."""
    db, user_ctx = _session_for(ctx)
    try:
        return cart_service.decrement_quantity(db, user_ctx, dish_id, by)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def remove_from_cart(ctx: Context, dish_id: str) -> dict[str, Any]:
    """Remove a dish from the signed-in user's cart and return the updated cart."""
    db, user_ctx = _session_for(ctx)
    try:
        return cart_service.remove_item(db, user_ctx, dish_id)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()


@mcp.tool()
async def find_better_deals(
    ctx: Context,
    dish_id: str,
    priority: str = "balanced",
    limit: int = 5,
    quantity: int = 1,
) -> dict[str, Any]:
    """GENIE SMART DEALS: compare a dish with compatible alternatives that are the
    same dish cheaper, a similar dish cheaper, or better value per piece.

    Returns explainable comparison cards with price difference, rating and ETA
    differences, caveats (quantity is compared only when the dish name states it)
    and whether the alternative needs a restaurant switch. Hard constraints (diet,
    allergens, open restaurants) always apply. The cart is never changed.
    `priority` is one of balanced, price, rating, speed."""
    db, user_ctx = _session_for(ctx)
    try:
        return deals_service.find_better_deals(
            db, user_ctx, dish_id, priority=priority, limit=max(1, min(limit, 10)), quantity=max(1, quantity)
        )
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    finally:
        db.close()
