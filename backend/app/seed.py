"""Idempotent dataset import with validation.

JSON is the canonical source; the CSV copies are cross-checked against it.
Running this twice changes nothing (rows are upserted by their original ids).
"""
from __future__ import annotations

import csv
import json
import logging
import re
from pathlib import Path

from sqlalchemy.orm import Session

from .config import DATA_DIR
from .models import Dish, Restaurant

logger = logging.getLogger("twiggy.seed")

REQUIRED_RESTAURANT_FIELDS = {
    "id", "name", "city", "cuisine", "description", "lat", "lng", "rating", "open_hours", "is_open", "price_band",
}
REQUIRED_DISH_FIELDS = {
    "id", "restaurant_id", "name", "veg_type", "jain_friendly", "spice_level", "allergens", "price",
    "prep_minutes", "rating",
}


class DatasetError(Exception):
    pass


def _load_json(name: str):
    path = Path(DATA_DIR) / name
    if not path.exists():
        raise DatasetError(f"dataset file missing: {path}")
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _load_csv(name: str) -> list[dict]:
    path = Path(DATA_DIR) / name
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def validate_dataset(restaurants: list[dict], dishes: list[dict]) -> dict:
    """Raise DatasetError on any structural problem; return a validation report."""
    problems: list[str] = []
    if not isinstance(restaurants, list) or not isinstance(dishes, list):
        raise DatasetError("restaurants.json and dishes.json must be JSON arrays")
    if len(restaurants) != 120:
        problems.append(f"expected 120 restaurants, found {len(restaurants)}")
    if len(dishes) != 3000:
        problems.append(f"expected 3000 dishes, found {len(dishes)}")

    seen_r: set[str] = set()
    for r in restaurants:
        missing = REQUIRED_RESTAURANT_FIELDS - set(r)
        if missing:
            problems.append(f"restaurant {r.get('id')} missing fields {sorted(missing)}")
            continue
        if r["id"] in seen_r:
            problems.append(f"duplicate restaurant id {r['id']}")
        seen_r.add(r["id"])
        if not re.fullmatch(r"R\d{3}", r["id"]):
            problems.append(f"unexpected restaurant id format {r['id']}")
        if not isinstance(r["is_open"], bool):
            problems.append(f"restaurant {r['id']} is_open is not boolean")
        if not isinstance(r["price_band"], int) or not 1 <= r["price_band"] <= 4:
            problems.append(f"restaurant {r['id']} price_band out of range")
        if not isinstance(r["lat"], (int, float)) or not isinstance(r["lng"], (int, float)):
            problems.append(f"restaurant {r['id']} has non-numeric coordinates")

    seen_d: set[str] = set()
    per_restaurant: dict[str, int] = {}
    for d in dishes:
        missing = REQUIRED_DISH_FIELDS - set(d)
        if missing:
            problems.append(f"dish {d.get('id')} missing fields {sorted(missing)}")
            continue
        if d["id"] in seen_d:
            problems.append(f"duplicate dish id {d['id']}")
        seen_d.add(d["id"])
        if not re.fullmatch(r"D\d{4}", d["id"]):
            problems.append(f"unexpected dish id format {d['id']}")
        if d["restaurant_id"] not in seen_r:
            problems.append(f"dish {d['id']} references unknown restaurant {d['restaurant_id']}")
        if d["veg_type"] not in ("veg", "egg", "nonveg"):
            problems.append(f"dish {d['id']} has invalid veg_type {d['veg_type']}")
        if not isinstance(d["jain_friendly"], bool):
            problems.append(f"dish {d['id']} jain_friendly is not boolean")
        if not isinstance(d["allergens"], list):
            problems.append(f"dish {d['id']} allergens is not a list")
        if not isinstance(d["price"], (int, float)) or d["price"] <= 0:
            problems.append(f"dish {d['id']} has invalid price")
        if not isinstance(d["prep_minutes"], int) or d["prep_minutes"] <= 0:
            problems.append(f"dish {d['id']} has invalid prep_minutes")
        if not isinstance(d["spice_level"], int) or not 0 <= d["spice_level"] <= 5:
            problems.append(f"dish {d['id']} spice_level out of range")
        per_restaurant[d["restaurant_id"]] = per_restaurant.get(d["restaurant_id"], 0) + 1

    for rid, count in per_restaurant.items():
        if count != 25:
            problems.append(f"restaurant {rid} has {count} dishes (expected 25)")
    missing_menu = seen_r - set(per_restaurant)
    if missing_menu:
        problems.append(f"restaurants without dishes: {sorted(missing_menu)}")

    if "R001" not in seen_r:
        problems.append("required restaurant R001 missing")
    if "D0001" not in seen_d:
        problems.append("required dish D0001 missing")

    if problems:
        raise DatasetError("dataset validation failed:\n - " + "\n - ".join(problems[:40]))

    return {
        "restaurants": len(restaurants),
        "dishes": len(dishes),
        "cities": sorted({r["city"] for r in restaurants}),
        "restaurants_without_dishes": len(missing_menu),
    }


def cross_check_csv(restaurants: list[dict], dishes: list[dict]) -> dict:
    """Verify the CSV mirrors agree with the canonical JSON."""
    report = {"restaurants_csv_rows": 0, "dishes_csv_rows": 0, "mismatches": []}
    r_csv = _load_csv("restaurants.csv")
    d_csv = _load_csv("dishes.csv")
    report["restaurants_csv_rows"] = len(r_csv)
    report["dishes_csv_rows"] = len(d_csv)
    if r_csv:
        json_by_id = {r["id"]: r for r in restaurants}
        for row in r_csv:
            src = json_by_id.get(row["id"])
            if src is None:
                report["mismatches"].append(f"restaurants.csv: {row['id']} not in JSON")
                continue
            if row["name"] != src["name"] or row["city"] != src["city"]:
                report["mismatches"].append(f"restaurants.csv: {row['id']} name/city differs")
    if d_csv:
        json_by_id = {d["id"]: d for d in dishes}
        for row in d_csv:
            src = json_by_id.get(row["id"])
            if src is None:
                report["mismatches"].append(f"dishes.csv: {row['id']} not in JSON")
                continue
            csv_allergens = sorted(a for a in (row["allergens"] or "").split(";") if a)
            if csv_allergens != sorted(src["allergens"]):
                report["mismatches"].append(f"dishes.csv: {row['id']} allergens differ")
            if float(row["price"]) != float(src["price"]):
                report["mismatches"].append(f"dishes.csv: {row['id']} price differs")
    return report


def seed_database(db: Session, *, verify_csv: bool = True) -> dict:
    """Upsert the dataset. Safe to call repeatedly."""
    restaurants = _load_json("restaurants.json")
    dishes = _load_json("dishes.json")
    report = validate_dataset(restaurants, dishes)
    if verify_csv:
        report["csv_check"] = cross_check_csv(restaurants, dishes)

    existing_r = {r.id: r for r in db.query(Restaurant).all()}
    existing_d = {d.id: d for d in db.query(Dish).all()}

    created_r = updated_r = 0
    for src in restaurants:
        row = existing_r.get(src["id"])
        values = {
            "name": src["name"],
            "city": src["city"],
            "cuisine": src["cuisine"],
            "description": src["description"],
            "lat": float(src["lat"]),
            "lng": float(src["lng"]),
            "rating": float(src["rating"]),
            "open_hours": src["open_hours"],
            "is_open": bool(src["is_open"]),
            "price_band": int(src["price_band"]),
        }
        if row is None:
            db.add(Restaurant(id=src["id"], **values))
            created_r += 1
        else:
            for k, v in values.items():
                setattr(row, k, v)
            updated_r += 1
    db.flush()

    created_d = updated_d = 0
    for src in dishes:
        row = existing_d.get(src["id"])
        values = {
            "restaurant_id": src["restaurant_id"],
            "name": src["name"],
            "veg_type": src["veg_type"],
            "jain_friendly": bool(src["jain_friendly"]),
            "spice_level": int(src["spice_level"]),
            "allergens": json.dumps(src["allergens"]),
            "price": float(src["price"]),
            "prep_minutes": int(src["prep_minutes"]),
            "rating": float(src["rating"]),
        }
        if row is None:
            db.add(Dish(id=src["id"], **values))
            created_d += 1
        else:
            for k, v in values.items():
                setattr(row, k, v)
            updated_d += 1
    db.commit()

    report.update(
        {
            "restaurants_created": created_r,
            "restaurants_updated": updated_r,
            "dishes_created": created_d,
            "dishes_updated": updated_d,
        }
    )
    logger.info("dataset seeded: %s", report)
    return report


def load_intents() -> list[dict]:
    return _load_json("intents.json")
