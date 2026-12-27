"""Smart Deals endpoints."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_ctx
from ..services import cart as cart_service
from ..services import deals as deals_service
from ..services.common import UserContext

router = APIRouter(prefix="/api/deals", tags=["deals"])


@router.get("")
def deals_for_dish(
    dish_id: str = Query(...),
    priority: str = Query(default="balanced"),
    limit: int = Query(default=5, ge=1, le=10),
    quantity: int = Query(default=1, ge=1, le=20),
    ctx: UserContext = Depends(get_ctx),
    db: Session = Depends(get_db),
):
    try:
        return deals_service.find_better_deals(
            db, ctx, dish_id, priority=priority, limit=limit, quantity=quantity
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/cart")
def deals_for_cart(priority: str = Query(default="balanced"), ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    view = cart_service.cart_view(db, ctx)
    if not view["items"]:
        return {"groups": [], "potential_dish_price_saving": 0, "comparison_basis": "Cart is empty."}
    return deals_service.deals_for_cart(db, ctx, view, priority=priority)
