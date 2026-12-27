"""Authentication dependencies and user provisioning helpers."""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import CITY_CENTERS
from .db import get_db
from .models import AuthToken, Profile, User
from .security import hash_password, hash_token, new_bearer_token, token_expiry
from .services.common import UserContext


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def authenticate_token(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    row = db.scalars(select(AuthToken).where(AuthToken.token_hash == hash_token(token))).one_or_none()
    if row is None or row.revoked:
        return None
    if _aware(row.expires_at) <= datetime.now(timezone.utc):
        return None
    return db.get(User, row.user_id)


def issue_token(db: Session, user: User) -> str:
    token = new_bearer_token()
    db.add(AuthToken(user_id=user.id, token_hash=hash_token(token), expires_at=token_expiry()))
    db.commit()
    return token


def create_user(
    db: Session,
    *,
    email: str | None = None,
    password: str | None = None,
    name: str = "Twiggy user",
    diet: str = "nonveg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: float | None = None,
    is_eval_user: bool = False,
) -> tuple[User, str]:
    """Create a user + profile and return (user, bearer token)."""
    if city not in CITY_CENTERS:
        city = "Bengaluru"
    lat, lng = CITY_CENTERS[city]
    email = email or f"eval-{secrets.token_hex(8)}@eval.twiggy.local"
    password = password or secrets.token_urlsafe(24)
    user = User(
        email=email.lower(),
        name=name,
        password_hash=hash_password(password),
        is_eval_user=is_eval_user,
    )
    db.add(user)
    db.flush()
    db.add(
        Profile(
            user_id=user.id,
            diet=diet,
            allergens=json.dumps(allergens or []),
            city=city,
            address=f"City centre, {city}",
            lat=lat,
            lng=lng,
            budget=budget,
        )
    )
    db.commit()
    db.refresh(user)
    token = issue_token(db, user)
    return user, token


def get_current_user(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    user = authenticate_token(db, authorization.split(" ", 1)[1].strip())
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return user


def get_ctx(user: User = Depends(get_current_user)) -> UserContext:
    return UserContext.from_user(user)


def user_public(user: User) -> dict:
    profile = user.profile
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "diet": profile.diet if profile else "nonveg",
        "allergens": json.loads(profile.allergens or "[]") if profile else [],
        "city": profile.city if profile else "Bengaluru",
        "address": profile.address if profile else "",
        "lat": profile.lat if profile else None,
        "lng": profile.lng if profile else None,
        "budget": profile.budget if profile else None,
        "is_eval_user": user.is_eval_user,
    }
