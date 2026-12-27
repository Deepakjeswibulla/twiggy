"""Shared helpers: the per-user context every service takes."""
from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy.orm import Session

from ..config import CITY_CENTERS
from ..models import Cart, Profile, User
from ..safety import normalize_allergens


@dataclass
class UserContext:
    user_id: int
    diet: str
    allergens: list[str]
    city: str
    lat: float
    lng: float
    budget: float | None
    address: str

    @classmethod
    def from_user(cls, user: User) -> "UserContext":
        profile = user.profile or Profile(user_id=user.id)
        try:
            allergens = json.loads(profile.allergens or "[]")
        except Exception:
            allergens = []
        return cls(
            user_id=user.id,
            diet=(profile.diet or "nonveg").lower(),
            allergens=normalize_allergens(allergens),
            city=profile.city or "Bengaluru",
            lat=profile.lat if profile.lat is not None else CITY_CENTERS["Bengaluru"][0],
            lng=profile.lng if profile.lng is not None else CITY_CENTERS["Bengaluru"][1],
            budget=profile.budget,
            address=profile.address or f"{profile.city or 'Bengaluru'} city centre",
        )


def get_or_create_cart(db: Session, user_id: int) -> Cart:
    cart = db.query(Cart).filter(Cart.user_id == user_id).one_or_none()
    if cart is None:
        cart = Cart(user_id=user_id)
        db.add(cart)
        db.commit()
        db.refresh(cart)
    return cart
