"""Dataset import tests."""
from __future__ import annotations

from app.db import SessionLocal
from app.models import Dish, Restaurant
from app.seed import seed_database, validate_dataset
from app.seed import _load_json


def test_dataset_files_validate():
    restaurants = _load_json("restaurants.json")
    dishes = _load_json("dishes.json")
    report = validate_dataset(restaurants, dishes)
    assert report["restaurants"] == 120
    assert report["dishes"] == 3000
    assert len(report["cities"]) == 6


def test_all_restaurants_and_dishes_imported():
    db = SessionLocal()
    try:
        assert db.query(Restaurant).count() == 120
        assert db.query(Dish).count() == 3000
    finally:
        db.close()


def test_original_ids_preserved():
    db = SessionLocal()
    try:
        ids = {r.id for r in db.query(Restaurant).all()}
        assert {"R001", "R120"} <= ids
        assert all(r.id.startswith("R") for r in db.query(Restaurant).all())
        dish_ids = {d.id for d in db.query(Dish).all()}
        assert {"D0001", "D3000"} <= dish_ids
    finally:
        db.close()


def test_every_dish_references_a_restaurant():
    db = SessionLocal()
    try:
        restaurant_ids = {r.id for r in db.query(Restaurant).all()}
        for dish in db.query(Dish).all():
            assert dish.restaurant_id in restaurant_ids
    finally:
        db.close()


def test_25_dishes_per_restaurant():
    db = SessionLocal()
    try:
        counts: dict[str, int] = {}
        for dish in db.query(Dish).all():
            counts[dish.restaurant_id] = counts.get(dish.restaurant_id, 0) + 1
        assert len(counts) == 120
        assert set(counts.values()) == {25}
    finally:
        db.close()


def test_seeding_is_idempotent():
    db = SessionLocal()
    try:
        first = seed_database(db)
        assert first["restaurants_created"] == 0 and first["dishes_created"] == 0
        assert first["restaurants_updated"] == 120 and first["dishes_updated"] == 3000
        assert db.query(Restaurant).count() == 120
        assert db.query(Dish).count() == 3000
    finally:
        db.close()


def test_known_ids_exist():
    db = SessionLocal()
    try:
        assert db.get(Restaurant, "R001") is not None
        assert db.get(Dish, "D0001") is not None
        assert db.get(Dish, "D0001").restaurant_id == "R001"
    finally:
        db.close()
