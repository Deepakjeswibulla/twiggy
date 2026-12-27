"""Shared pytest fixtures. Uses a throwaway SQLite database and the real app."""
from __future__ import annotations

import os
import pathlib
import tempfile

TEST_DB = pathlib.Path(tempfile.gettempdir()) / "twiggy_pytest.db"
if TEST_DB.exists():
    TEST_DB.unlink()
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB}"
os.environ.setdefault("SARVAM_API_KEY", "")
os.environ.setdefault("PREVIEW_TTL_SECONDS", "600")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def token(client):
    """A fresh user per test (veg, no allergens, Bengaluru)."""
    def _make(diet="veg", allergens=None, city="Bengaluru", budget=None):
        body = {"diet": diet, "allergens": allergens or [], "city": city}
        if budget is not None:
            body["budget"] = budget
        r = client.post("/api/eval/token", json=body)
        assert r.status_code == 200, r.text
        return r.json()["token"]

    return _make


@pytest.fixture()
def headers(token):
    return {"Authorization": f"Bearer {token()}"}
