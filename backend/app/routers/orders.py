"""Order endpoints: preview (confirmation), place, list, track, cancel."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_ctx
from ..schemas import PlaceOrderRequest
from ..services import orders as order_service
from ..services.common import UserContext

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post("/preview")
def preview(ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    return order_service.preview_order(db, ctx)


@router.post("", status_code=201)
def place(body: PlaceOrderRequest, ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    return order_service.place_order(db, ctx, body.confirmation_id, body.extra_confirmation)


@router.get("")
def list_orders(ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    orders = order_service.list_orders(db, ctx)
    return {"count": len(orders), "orders": orders}


@router.get("/checkout/{checkout_id}")
def track_checkout(checkout_id: str, ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    """All restaurant orders created by one multi-restaurant checkout."""
    return order_service.track_checkout(db, ctx, checkout_id)


@router.get("/{order_id}")
def track(order_id: int, ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    return order_service.track_order(db, ctx, order_id)


@router.post("/{order_id}/cancel")
def cancel(order_id: int, ctx: UserContext = Depends(get_ctx), db: Session = Depends(get_db)):
    return order_service.cancel_order(db, ctx, order_id)
