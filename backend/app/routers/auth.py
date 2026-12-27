"""Auth + profile endpoints."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import CITY_CENTERS
from ..db import get_db
from ..deps import create_user, get_current_user, issue_token, user_public
from ..models import Profile, User
from ..schemas import LoginRequest, ProfileUpdate, SignupRequest
from ..security import verify_password

router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/auth/signup", status_code=201)
def signup(body: SignupRequest, db: Session = Depends(get_db)):
    existing = db.scalars(select(User).where(User.email == body.email.lower())).one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    user, token = create_user(
        db,
        email=body.email,
        password=body.password,
        name=body.name,
        diet=body.diet,
        allergens=body.allergens,
        city=body.city,
        budget=body.budget,
    )
    return {"token": token, "user": user_public(user)}


@router.post("/auth/login")
def login(body: LoginRequest, db: Session = Depends(get_db)):
    user = db.scalars(select(User).where(User.email == body.email.lower())).one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return {"token": issue_token(db, user), "user": user_public(user)}


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    return user_public(user)


@router.patch("/me")
def update_me(body: ProfileUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    profile = user.profile or Profile(user_id=user.id)
    if profile.user_id is None:
        db.add(profile)
    if body.name is not None:
        user.name = body.name
    if body.diet is not None:
        profile.diet = body.diet
    if body.allergens is not None:
        profile.allergens = json.dumps(body.allergens)
    if body.city is not None:
        if body.city not in CITY_CENTERS:
            raise HTTPException(status_code=422, detail=f"city must be one of {sorted(CITY_CENTERS)}")
        if body.city != profile.city:
            profile.city = body.city
            if body.lat is None or body.lng is None:
                profile.lat, profile.lng = CITY_CENTERS[body.city]
                profile.address = f"City centre, {body.city}"
    if body.address is not None:
        profile.address = body.address
    if body.lat is not None and body.lng is not None:
        profile.lat, profile.lng = body.lat, body.lng
    if body.budget is not None:
        profile.budget = body.budget
    db.commit()
    db.refresh(user)
    return user_public(user)


@router.get("/cities")
def cities():
    return {"cities": sorted(CITY_CENTERS)}
