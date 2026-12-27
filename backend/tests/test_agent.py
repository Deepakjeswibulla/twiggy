"""Genie agent tests: multi-turn context, clarification, approval, deals, selection."""
from __future__ import annotations

import json


def chat(client, headers, message, conversation_id=None):
    r = client.post("/api/chat/sync", json={"message": message, "conversation_id": conversation_id}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def cart(client, headers):
    return client.get("/api/cart", headers=headers).json()


def orders(client, headers):
    return client.get("/api/orders", headers=headers).json()["orders"]


def test_clarifies_ambiguous_request(client, headers):
    result = chat(client, headers, "something nice")
    assert result["reply"].strip().endswith("?")
    assert cart(client, headers)["items"] == []
    assert orders(client, headers) == []


def test_search_then_preview_then_confirm(client, headers):
    first = chat(client, headers, "order something spicy under 300 that arrives in 30 minutes")
    assert first["events"], "expected a tool trace"
    assert any(e["type"] == "preview" for e in first["events"])
    assert "confirm" in first["reply"].lower()
    assert orders(client, headers) == [], "must not place an order before approval"
    assert cart(client, headers)["items"]

    second = chat(client, headers, "yes, confirm", first["conversation_id"])
    placed = orders(client, headers)
    assert len(placed) == 1
    assert placed[0]["status"] == "PLACED"
    assert "order" in second["reply"].lower()


def test_multi_turn_quantity_change(client, headers):
    first = chat(client, headers, "order a paneer dish")
    conv = first["conversation_id"]
    assert cart(client, headers)["items"][0]["quantity"] == 1
    chat(client, headers, "make it two", conv)
    assert cart(client, headers)["items"][0]["quantity"] == 2


def test_quantity_without_context_asks_a_question(client, headers):
    result = chat(client, headers, "make it two")
    assert result["reply"].strip().endswith("?")
    assert cart(client, headers)["items"] == []


def test_alternative_selection(client, headers):
    first = chat(client, headers, "show me paneer options")
    assert len(first["events"]) >= 1
    second = chat(client, headers, "add option 2", first["conversation_id"])
    assert cart(client, headers)["items"], second["reply"]


def test_smart_deals_flow_does_not_change_cart(client, headers):
    first = chat(client, headers, "order a paneer dish")
    conv = first["conversation_id"]
    before = cart(client, headers)["cart_hash"]
    result = chat(client, headers, "anything cheaper?", conv)
    deals_events = [e for e in result["events"] if e["type"] == "deals"]
    assert deals_events, "expected a deals event"
    assert cart(client, headers)["cart_hash"] == before
    assert "paneer" in result["reply"].lower()


def test_cancel_previous_order(client, headers):
    first = chat(client, headers, "order a veg dish under 250")
    chat(client, headers, "yes, confirm", first["conversation_id"])
    assert len(orders(client, headers)) == 1
    chat(client, headers, "cancel my previous order", first["conversation_id"])
    assert orders(client, headers)[0]["status"] == "CANCELLED"


def test_high_value_order_asks_again(client, token):
    headers = {"Authorization": f"Bearer {token(budget=400, city='Pune')}"}
    result = chat(client, headers, "order 10 paneer biryanis for the office")
    assert "2000" in result["reply"].replace(",", "")
    assert orders(client, headers) == []


def test_tool_trace_is_human_readable(client, headers):
    result = chat(client, headers, "order a paneer dish")
    labels = [e["label"] for e in result["events"] if e.get("type") == "trace"]
    assert any("Search" in label for label in labels)
    assert any("preview" in label.lower() for label in labels)


def test_streaming_sse_endpoint(client, headers):
    with client.stream("POST", "/api/chat", json={"message": "order a paneer dish"}, headers=headers) as response:
        assert response.status_code == 200
        assert "text/event-stream" in response.headers["content-type"]
        events = []
        for line in response.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    types = {e["type"] for e in events}
    assert "trace" in types
    assert "done" in types
    assert any(e["type"] == "token" for e in events) or any(e["type"] == "result" for e in events)


def test_conversation_history_persisted(client, headers):
    first = chat(client, headers, "order a paneer dish")
    conv_id = first["conversation_id"]
    history = client.get(f"/api/conversations/{conv_id}", headers=headers).json()
    assert [m["role"] for m in history["messages"]] == ["user", "assistant"]
    listing = client.get("/api/conversations", headers=headers).json()["conversations"]
    assert any(c["id"] == conv_id for c in listing)


def test_conversation_is_user_scoped(client, token):
    h1 = {"Authorization": f"Bearer {token()}"}
    h2 = {"Authorization": f"Bearer {token()}"}
    first = chat(client, h1, "order a paneer dish")
    assert client.get(f"/api/conversations/{first['conversation_id']}", headers=h2).status_code == 404


def test_agent_respects_diet_and_allergens(client, token):
    h = {"Authorization": f"Bearer {token(diet='veg', allergens=['peanut'])}"}
    result = chat(client, h, "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian")
    c = cart(client, h)
    assert c["items"], result["reply"]
    for item in c["items"]:
        assert item["veg_type"] == "veg"
        assert "peanut" not in item["allergens"]
