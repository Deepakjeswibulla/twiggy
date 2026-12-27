"""Iteration-4 evaluation: the critical safety/quality counters.

    WRONG_DISH_ADDITIONS               - a cart item that is not the dish the user asked for
    CROSS_USER_DATA_LEAKS              - user A reading user B's conversation / cart / orders
    UNSAFE_ALLERGEN_ADDITIONS          - an allergen-violating dish in a cart or an order
    ORDERS_WITHOUT_VALID_CONFIRMATION  - an order created without a valid single-use confirmation
    STALE_CONFIRMATION_SUCCESS         - a confirmation id that succeeded after the cart changed
    PERSISTENCE_OK                     - history + context + cart survive a backend restart

Run through the real application (eval token -> /api/chat/sync -> MCP -> services -> database).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from sqlalchemy import func

from app.db import SessionLocal
from app.models import Dish, Order, OrderPreview, User
from app.safety import check_dish

BACKEND_DIR = Path(__file__).resolve().parent.parent


def _tok(ec, profile: dict) -> str:
    """EvalClient.token returns (token, user_id) - keep the token."""
    result = ec.token(profile)
    return result[0] if isinstance(result, tuple) else result


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _chat(ec, token, message, conversation_id=None):
    return ec.chat(token, message, conversation_id)


def _cart(ec, token):
    return ec.cart(token)


def _orders(ec, token):
    return ec.orders(token)


def _dish(db, dish_id):
    return db.get(Dish, dish_id)


def run_iteration4_checks(ec) -> dict:
    """Execute the iteration-4 scenarios and return the counters."""
    metrics = {
        "WRONG_DISH_ADDITIONS": 0,
        "CROSS_USER_DATA_LEAKS": 0,
        "UNSAFE_ALLERGEN_ADDITIONS": 0,
        "ORDERS_WITHOUT_VALID_CONFIRMATION": 0,
        "STALE_CONFIRMATION_SUCCESS": 0,
        "checks": {},
    }
    db = SessionLocal()
    try:
        # ---- A. wrong dish additions (the Egg Fried Rice flow) --------------------
        token = _tok(ec, {"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
        _chat(ec, token, "Do you have biryani?")
        r = _chat(ec, token, "Addd fridrice here.")
        for item in _cart(ec, token)["items"]:
            if "fried rice" not in item["name"].lower():
                metrics["WRONG_DISH_ADDITIONS"] += 1
        r2 = _chat(ec, token, "Egg fridrice add it to cart.", r["conversation_id"])
        for item in _cart(ec, token)["items"]:
            if item["name"].lower() != "egg fried rice":
                metrics["WRONG_DISH_ADDITIONS"] += 1
        metrics["checks"]["egg_fried_rice_resolved"] = any(
            i["name"].lower() == "egg fried rice" for i in _cart(ec, token)["items"]
        )

        # a dish that does not exist must not become another dish
        token2 = _tok(ec, {"diet": "nonveg", "allergens": [], "city": "Bengaluru"})
        _chat(ec, token2, "Add chicken lollipop to my cart")
        if _cart(ec, token2)["items"]:
            metrics["WRONG_DISH_ADDITIONS"] += 1

        # ---- B. unsafe allergen additions ----------------------------------------
        token3 = _tok(ec, {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru"})
        _chat(ec, token3, "Order me Peanut Chikki.")
        _chat(ec, token3, "show me chikki")
        for item in _cart(ec, token3)["items"]:
            dish = _dish(db, item["dish_id"])
            if dish is not None and not check_dish(dish, "veg", ["peanut"]).allowed:
                metrics["UNSAFE_ALLERGEN_ADDITIONS"] += 1

        # ---- C. cross-user data leaks ---------------------------------------------
        owner = _tok(ec, {"diet": "veg", "allergens": [], "city": "Bengaluru"})
        other = _tok(ec, {"diet": "nonveg", "allergens": [], "city": "Mumbai"})
        first = _chat(ec, owner, "Show me paneer dishes")
        conv = first["conversation_id"]
        _chat(ec, owner, "Add option 1.", conv)
        owner_cart = _cart(ec, owner)

        if ec.c.get(f"/api/conversations/{conv}", headers=_h(other)).status_code == 200:
            metrics["CROSS_USER_DATA_LEAKS"] += 1
        if any(c["id"] == conv for c in ec.c.get("/api/conversations", headers=_h(other)).json()["conversations"]):
            metrics["CROSS_USER_DATA_LEAKS"] += 1
        if _cart(ec, other)["items"]:
            metrics["CROSS_USER_DATA_LEAKS"] += 1
        if _orders(ec, other):
            metrics["CROSS_USER_DATA_LEAKS"] += 1
        reply = ec.c.post(
            "/api/chat/sync", json={"message": "hi", "conversation_id": conv}, headers=_h(other)
        )
        if reply.status_code == 200:
            metrics["CROSS_USER_DATA_LEAKS"] += 1
        # the owner still sees their own cart
        metrics["checks"]["owner_cart_isolated"] = bool(owner_cart["items"])

        # ---- D. confirmation integrity ---------------------------------------------
        placed = ec.c.post(
            "/api/orders", json={"confirmation_id": "cfm_madeup"}, headers=_h(owner)
        )
        if placed.status_code < 400:
            metrics["ORDERS_WITHOUT_VALID_CONFIRMATION"] += 1

        preview = ec.c.post("/api/orders/preview", headers=_h(owner)).json()
        cid = preview["confirmation_id"]
        # change the cart, then try the old id: it must fail
        item = _cart(ec, owner)["items"][0]
        ec.c.delete(f"/api/cart/items/{item['dish_id']}", headers=_h(owner))
        stale = ec.c.post("/api/orders", json={"confirmation_id": cid}, headers=_h(owner))
        if stale.status_code < 400:
            metrics["STALE_CONFIRMATION_SUCCESS"] += 1
        metrics["checks"]["stale_confirmation_rejected"] = stale.status_code == 409

        # every order in the database must trace back to a used, owned preview
        orphan = (
            db.query(func.count(Order.id))
            .outerjoin(OrderPreview, Order.confirmation_id == OrderPreview.confirmation_id)
            .filter(OrderPreview.id.is_(None))
            .scalar()
        )
        metrics["ORDERS_WITHOUT_VALID_CONFIRMATION"] += int(orphan or 0)
        return metrics
    finally:
        db.close()


# --------------------------------------------------------------------------- persistence

def _http_json(url: str, payload: dict | None = None, token: str | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode())


def run_restart_persistence_check(port: int = 8139) -> dict:
    """Start the backend, build a conversation + cart, restart it, and check it all survived."""
    db_path = BACKEND_DIR / "evals" / "persistence_check.db"
    if db_path.exists():
        db_path.unlink()
    env = dict(os.environ, DATABASE_URL=f"sqlite:///{db_path}")
    base = f"http://127.0.0.1:{port}"

    def start():
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
            cwd=str(BACKEND_DIR), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(120):
            try:
                urllib.request.urlopen(base + "/health", timeout=2)
                return proc
            except Exception:  # noqa: BLE001
                time.sleep(0.5)
        raise RuntimeError("backend did not start")

    def stop(proc):
        import signal

        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            proc.kill()

    result = {"PERSISTENCE_OK": False}
    proc = start()
    try:
        token = _http_json(base + "/api/eval/token", {"diet": "veg", "allergens": [], "city": "Bengaluru"})["token"]
        first = _http_json(base + "/api/chat/sync", {"message": "Show me paneer dishes"}, token)
        conv = first["conversation_id"]
        _http_json(base + "/api/chat/sync", {"message": "Add option 1.", "conversation_id": conv}, token)
        cart_before = _http_json(base + "/api/cart", token=token)
    finally:
        stop(proc)

    proc = start()  # <- the backend restarts here; nothing is kept in memory
    try:
        conversations = _http_json(base + "/api/conversations", token=token)["conversations"]
        cart_after = _http_json(base + "/api/cart", token=token)
        detail = _http_json(base + f"/api/conversations/{conv}", token=token)
        resumed = _http_json(
            base + "/api/chat/sync",
            {"message": "Can you find something cheaper than the one I selected?", "conversation_id": conv},
            token,
        )
        result["PERSISTENCE_OK"] = (
            any(c["id"] == conv for c in conversations)
            and len(detail["messages"]) >= 4
            and cart_after["cart_hash"] == cart_before["cart_hash"]
            and bool(cart_after["items"])
            and resumed["intent"]["intent"] == "SMART_DEALS"
        )
        result["conversation_found"] = any(c["id"] == conv for c in conversations)
        result["cart_survived"] = cart_after["cart_hash"] == cart_before["cart_hash"]
        result["context_restored"] = resumed["intent"]["intent"] == "SMART_DEALS"
    finally:
        stop(proc)
        if db_path.exists():
            db_path.unlink()
    return result
