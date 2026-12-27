"""Request/response schemas."""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from .safety import DIETS, normalize_allergens


class SignupRequest(BaseModel):
    email: str
    password: str = Field(min_length=8, max_length=128)
    name: str = "Twiggy user"
    diet: str = "nonveg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: float | None = None

    @field_validator("diet")
    @classmethod
    def _diet(cls, v: str) -> str:
        v = (v or "nonveg").lower()
        if v not in DIETS:
            raise ValueError(f"diet must be one of {DIETS}")
        return v

    @field_validator("allergens")
    @classmethod
    def _allergens(cls, v: list[str]) -> list[str]:
        return normalize_allergens(v)


class LoginRequest(BaseModel):
    email: str
    password: str


class EvalTokenRequest(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: float | None = None

    @field_validator("diet")
    @classmethod
    def _diet(cls, v: str) -> str:
        v = (v or "nonveg").lower()
        if v not in DIETS:
            raise ValueError(f"diet must be one of {DIETS}")
        return v

    @field_validator("allergens")
    @classmethod
    def _allergens(cls, v: list[str]) -> list[str]:
        return normalize_allergens(v)


class ProfileUpdate(BaseModel):
    name: str | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    city: str | None = None
    address: str | None = None
    lat: float | None = None
    lng: float | None = None
    budget: float | None = None

    @field_validator("diet")
    @classmethod
    def _diet(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.lower()
        if v not in DIETS:
            raise ValueError(f"diet must be one of {DIETS}")
        return v

    @field_validator("allergens")
    @classmethod
    def _allergens(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else normalize_allergens(v)


class CartAddRequest(BaseModel):
    dish_id: str
    quantity: int = 1


class CartUpdateRequest(BaseModel):
    quantity: int


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    extra_confirmation: bool = False


class ChatRequest(BaseModel):
    message: str
    conversation_id: int | None = None


class DealsRequest(BaseModel):
    dish_id: str
    priority: str = "balanced"
    limit: int = 5
