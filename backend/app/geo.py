"""Distance and delivery-ETA maths.

Dataset README: "Delivery ETA = prep_minutes + travel time from the restaurant's
lat/lng to the user's address." Travel time uses the haversine great-circle
distance and a configurable average speed (settings.travel_speed_kmh, default
20 km/h for Indian city traffic).
"""
from __future__ import annotations

import math

from .config import settings

EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def travel_minutes(distance_km: float, speed_kmh: float | None = None) -> int:
    speed = speed_kmh or settings.travel_speed_kmh
    return max(1, math.ceil(distance_km / speed * 60))


def delivery_eta_minutes(prep_minutes: int, distance_km: float, speed_kmh: float | None = None) -> int:
    """ETA for a single dish from a restaurant to the user."""
    return int(prep_minutes) + travel_minutes(distance_km, speed_kmh)


def cart_eta_minutes(prep_minutes: list[int], distance_km: float) -> int:
    """A kitchen cooks a cart in parallel: the slowest dish's prep time governs."""
    prep = max(prep_minutes) if prep_minutes else 0
    return prep + travel_minutes(distance_km)
