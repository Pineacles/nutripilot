"""Typical portions of catalog foods: loaded from the data file, shown in search and detail."""

from __future__ import annotations

import pytest

from app.models.food import Food
from app.models.nutrient import Nutrient
from app.services import portion_service

pytestmark = pytest.mark.asyncio


async def _catalog_food(db, name):
    food = Food(name=name, source="swiss_db")
    db.add(food)
    await db.flush()
    db.add(Nutrient(food_id=food.id, kcal=400, protein=8))
    await db.commit()
    return food.id


async def test_the_data_file_names_a_source_for_every_portion():
    data = portion_service.read_data()
    assert len(data) >= 50
    for entry in data:
        assert entry["portions"], entry["food"]
        for p in entry["portions"]:
            assert p["label"] and 0 < p["grams"] < 3000 and p["source"], (entry["food"], p)
            assert "—" not in p["label"] + p["source"]
    croissant = next(e for e in data if e["food"] == "Croissant (average)")
    labels = {p["label"]: p["grams"] for p in croissant["portions"]}
    assert labels["1 mini apero croissant (Swiss, finger-sized)"] == 20
    assert labels["1 small croissant"] == 42


async def test_portions_load_once_and_show_in_search_and_detail(async_client, auth_headers, db_session):
    food_id = await _catalog_food(db_session, "Croissant (average)")
    first = await portion_service.load_portions(db_session)
    again = await portion_service.load_portions(db_session)
    assert first == again > 0, "loading twice replaces, never doubles"

    found = (await async_client.get("/api/foods/search?q=Croissant (average)", headers=auth_headers)).json()
    hit = next(r for r in found if r["id"] == str(food_id))
    grams = [p["grams"] for p in hit["portions"]]
    assert grams == sorted(grams) and 20 in grams and 42 in grams
    assert all(p["source"] for p in hit["portions"])
    assert hit["servings"] == []

    # A user's own named serving shows next to them, only for that user.
    resp = await async_client.post(f"/api/foods/{food_id}/servings", json={"label": "mom's mini", "grams": 22}, headers=auth_headers)
    assert resp.status_code == 201
    found = (await async_client.get("/api/foods/search?q=Croissant (average)", headers=auth_headers)).json()
    hit = next(r for r in found if r["id"] == str(food_id))
    assert [(s["label"], s["grams"]) for s in hit["servings"]] == [("mom's mini", 22)]

    detail = (await async_client.get(f"/api/foods/{food_id}", headers=auth_headers)).json()
    assert {p["label"] for p in detail["portions"]} >= {"1 small croissant", "1 medium croissant"}


async def test_a_food_with_no_typical_portions_gets_empty_lists(async_client, auth_headers):
    resp = await async_client.post("/api/foods", json={"name": "Portionless test food", "nutrients": {"kcal": 100}}, headers=auth_headers)
    fid = resp.json()["id"]
    found = (await async_client.get("/api/foods/search?q=Portionless test food", headers=auth_headers)).json()
    hit = next(r for r in found if r["id"] == fid)
    assert hit["portions"] == [] and hit["servings"] == []
