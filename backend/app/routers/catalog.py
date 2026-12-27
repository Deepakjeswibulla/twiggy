"""Catalog endpoints: restaurant search, menus, dish detail."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_ctx, get_current_user
from ..models import User
from ..services import catalog
from ..services.common import UserContext

router = APIRouter(prefix="/api", tags=["catalog"])


@router.get("/restaurants")
def search_restaurants(
    city: str | None = None,
    query: str | None = None,
    cuisine: str | None = None,
    min_rating: float | None = None,
    max_price_band: int | None = None,
    max_eta_minutes: int | None = None,
    max_price: float | None = None,
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    veg_only: bool = False,
    jain_only: bool = False,
    only_open: bool = True,
    limit: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_ctx),
):
    results = catalog.search_restaurants(
        db,
        ctx,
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
        limit=limit,
    )
    return {"count": len(results), "city": city or ctx.city, "restaurants": results}


@router.get("/dishes")
def search_dishes(
    query: str | None = None,
    query_any: str | None = None,
    city: str | None = None,
    cuisine: str | None = None,
    min_spice: int | None = Query(default=None, ge=0, le=5),
    max_spice: int | None = Query(default=None, ge=0, le=5),
    max_price: float | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    veg_only: bool = False,
    jain_only: bool = False,
    sort: str = Query(default="rating", pattern="^(rating|price|spice|eta)$"),
    limit: int = Query(default=12, ge=1, le=50),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    ctx: UserContext = Depends(get_ctx),
):
    """Flat dish search across the whole menu, with attribute filters.

    Only dishes compatible with the caller's diet and allergens are returned.
    `query_any` is a comma-separated list of terms: a dish matches when any of
    them appears in its name (food categories such as sweets or snacks).
    """
    dishes = catalog.search_dishes(
        db,
        ctx,
        query=query,
        query_any=[t.strip() for t in (query_any or "").split(",") if t.strip()] or None,
        city=city,
        cuisine=cuisine,
        min_spice=min_spice,
        max_spice=max_spice,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        veg_only=veg_only,
        jain_only=jain_only,
        sort=sort,
        limit=limit,
        offset=offset,
    )
    return {"count": len(dishes), "offset": offset, "city": city or ctx.city, "dishes": dishes}


@router.get("/restaurants/{restaurant_id}/menu")
def get_menu(restaurant_id: str, db: Session = Depends(get_db), ctx: UserContext = Depends(get_ctx)):
    try:
        return catalog.get_menu(db, ctx, restaurant_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/dishes/{dish_id}")
def get_dish(dish_id: str, db: Session = Depends(get_db), ctx: UserContext = Depends(get_ctx)):
    try:
        return catalog.dish_detail(db, ctx, dish_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/cuisines")
def cuisines(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    from sqlalchemy import select

    from ..models import Restaurant

    rows = db.scalars(select(Restaurant.cuisine).distinct()).all()
    return {"cuisines": sorted(rows)}
