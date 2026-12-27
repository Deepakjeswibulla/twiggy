"""MCP server tests: the eight mandatory tools, auth, schemas, isolation."""
from __future__ import annotations

import asyncio

import pytest

from app.agent.mcp_client import McpToolClient, ToolCallFailed

MANDATORY_TOOLS = [
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "cancel_order",
]


def call(token: str, name: str, arguments: dict | None = None) -> dict:
    async def _run():
        async with McpToolClient(token) as client:
            return await client.call_tool(name, arguments or {})

    return asyncio.run(_run())


def list_tools(token: str) -> list[dict]:
    async def _run():
        async with McpToolClient(token) as client:
            return await client.list_tools()

    return asyncio.run(_run())


def test_all_mandatory_tools_exposed_with_schemas(token):
    tools = {t["name"]: t for t in list_tools(token())}
    for name in MANDATORY_TOOLS:
        assert name in tools, f"missing MCP tool {name}"
        schema = tools[name]["input_schema"]
        assert schema.get("type") == "object"
        assert "properties" in schema
        assert tools[name]["description"], f"{name} has no description"
    assert "find_better_deals" in tools
    assert "dish_id" in tools["add_to_cart"]["input_schema"]["properties"]
    assert "confirmation_id" in tools["place_order"]["input_schema"]["properties"]


def test_mcp_rejects_missing_and_invalid_bearer(token):
    async def _run_bad():
        async with McpToolClient("twg_not_a_real_token") as client:
            return await client.call_tool("view_cart", {})

    with pytest.raises(ToolCallFailed) as excinfo:
        asyncio.run(_run_bad())
    assert "unauthorized" in str(excinfo.value).lower()


def test_get_menu_r001(token):
    result = call(token(), "get_menu", {"restaurant_id": "R001"})
    assert result["id"] == "R001"
    assert len(result["dishes"]) == 25
    assert all("compatible" in d for d in result["dishes"])


def test_add_to_cart_d0001(token):
    tok = token()
    result = call(tok, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    assert result["items"][0]["dish_id"] == "D0001"
    assert result["subtotal"] == result["items"][0]["unit_price"]
    cart = call(tok, "view_cart")
    assert cart["items"][0]["dish_id"] == "D0001"


def test_search_restaurants_tool(token):
    result = call(token(diet="veg", allergens=["peanut"], city="Bengaluru"), "search_restaurants", {"limit": 5})
    assert result["count"] > 0
    for restaurant in result["restaurants"]:
        for dish in restaurant["matching_dishes"]:
            assert dish["veg_type"] == "veg"
            assert "peanut" not in dish["allergens"]


def test_full_order_flow_through_mcp(token):
    tok = token()
    call(tok, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    preview = call(tok, "preview_order")
    assert preview["confirmation_id"].startswith("cfm_")
    order = call(tok, "place_order", {"confirmation_id": preview["confirmation_id"]})
    assert order["status"] == "PLACED"
    tracked = call(tok, "track_order", {"order_id": order["order_id"]})
    assert tracked["order_id"] == order["order_id"]
    cancelled = call(tok, "cancel_order", {"order_id": order["order_id"]})
    assert cancelled["status"] == "CANCELLED"


def test_place_order_requires_valid_confirmation(token):
    tok = token()
    call(tok, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    with pytest.raises(ToolCallFailed) as excinfo:
        call(tok, "place_order", {"confirmation_id": "cfm_guessed_by_model"})
    assert "confirmation" in str(excinfo.value).lower()


def test_cross_user_confirmation_rejected(token):
    a, b = token(), token()
    call(a, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    cid = call(a, "preview_order")["confirmation_id"]
    with pytest.raises(ToolCallFailed) as excinfo:
        call(b, "place_order", {"confirmation_id": cid})
    assert "different user" in str(excinfo.value).lower()


def test_cross_user_order_access_rejected(token):
    a, b = token(), token()
    call(a, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    cid = call(a, "preview_order")["confirmation_id"]
    order = call(a, "place_order", {"confirmation_id": cid})
    with pytest.raises(ToolCallFailed):
        call(b, "track_order", {"order_id": order["order_id"]})
    with pytest.raises(ToolCallFailed):
        call(b, "cancel_order", {"order_id": order["order_id"]})


def test_invalid_inputs_rejected(token):
    tok = token()
    with pytest.raises(ToolCallFailed):
        call(tok, "get_menu", {"restaurant_id": "R999"})
    with pytest.raises(ToolCallFailed):
        call(tok, "add_to_cart", {"dish_id": "D9999", "quantity": 1})
    with pytest.raises(ToolCallFailed):
        call(tok, "add_to_cart", {"dish_id": "D0001", "quantity": 0})
    with pytest.raises(ToolCallFailed):
        call(tok, "track_order", {"order_id": 999999})


def test_allergen_enforced_through_mcp(token):
    from app.db import SessionLocal
    from app.models import Dish, Restaurant

    db = SessionLocal()
    try:
        dish = next(d for d in db.query(Dish).all()
                    if '"peanut"' in d.allergens and d.veg_type == "veg"
                    and db.get(Restaurant, d.restaurant_id).is_open)
        dish_id = dish.id
    finally:
        db.close()
    tok = token(diet="veg", allergens=["peanut"])
    with pytest.raises(ToolCallFailed) as excinfo:
        call(tok, "add_to_cart", {"dish_id": dish_id, "quantity": 1})
    assert "peanut" in str(excinfo.value).lower()


def test_find_better_deals_tool(token):
    result = call(token(), "find_better_deals", {"dish_id": "D0001", "limit": 3})
    assert result["reference"]["dish"]["dish_id"] == "D0001"
    assert "comparison_basis" in result
    for deal in result["deals"]:
        assert deal["dish"]["compatible"] is True
        assert deal["reasons"] and deal["caveats"]


def test_list_orders_and_update_cart_item_extras(token):
    tok = token()
    call(tok, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    cart = call(tok, "update_cart_item", {"dish_id": "D0001", "quantity": 3})
    assert cart["items"][0]["quantity"] == 3
    orders = call(tok, "list_orders")
    assert orders["count"] == 0
