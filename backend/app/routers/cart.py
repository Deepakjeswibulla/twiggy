"""Cart endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_ctx
from ..schemas import CartAddRequest, CartUpdateRequest
from ..services import cart as cart_service
from ..services.common import UserContext

router = APIRouter(prefix="/api/cart", tags=["cart"])


@router.get("")
def view_cart(ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    return cart_service.cart_view(db, ctx)


@router.post("/items")
def add_item(body: CartAddRequest, ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    return cart_service.add_item(db, ctx, body.dish_id, body.quantity)


@router.patch("/items/{dish_id}")
def update_item(dish_id: str, body: CartUpdateRequest, ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    return cart_service.update_quantity(db, ctx, dish_id, body.quantity)


@router.post("/items/{dish_id}/decrement")
def decrement_item(dish_id: str, by: int = 1, ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    """Remove `by` units of one dish. The line item is removed only when nothing is left."""
    return cart_service.decrement_quantity(db, ctx, dish_id, by)


@router.delete("/items/{dish_id}")
def remove_item(dish_id: str, ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    return cart_service.remove_item(db, ctx, dish_id)


@router.delete("")
def clear_cart(ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    return cart_service.clear_cart(db, ctx)
