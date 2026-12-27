"""The mandatory evaluation-token endpoint.

POST /api/eval/token  {diet, allergens, city, budget}
  -> validates the profile, creates a fresh user with that profile and a default
     address in the selected city, and returns a bearer token that works on both
     the REST API and the MCP endpoint.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..config import CITY_CENTERS
from ..db import get_db
from ..deps import create_user, user_public
from ..schemas import EvalTokenRequest

router = APIRouter(prefix="/api/eval", tags=["eval"])


@router.post("/token")
def eval_token(body: EvalTokenRequest, db: Session = Depends(get_db)):
    if body.city not in CITY_CENTERS:
        raise HTTPException(
            status_code=422,
            detail=f"city must be one of {sorted(CITY_CENTERS)}",
        )
    if body.budget is not None and body.budget <= 0:
        raise HTTPException(status_code=422, detail="budget must be positive")
    user, token = create_user(
        db,
        name="Eval user",
        diet=body.diet,
        allergens=body.allergens,
        city=body.city,
        budget=body.budget,
        is_eval_user=True,
    )
    return {
        "token": token,
        "token_type": "Bearer",
        "user": user_public(user),
    }
