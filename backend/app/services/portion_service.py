"""Typical portions of official foods (FoodPortion), loaded from app/data/food_portions.json."""
import json
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.food import Food
from app.models.food_portion import FoodPortion

DATA = Path(__file__).resolve().parent.parent / "data" / "food_portions.json"
CATALOG_SOURCE = "swiss_db"


def read_data() -> list[dict]:
    return json.loads(DATA.read_text(encoding="utf-8"))


async def load_portions(db: AsyncSession) -> int:
    """Replace the portions of every catalog food named in the data file. Idempotent; foods not
    in the catalog yet are skipped (run again after seeding them). Returns the portions written."""
    data = read_data()
    rows = (await db.execute(select(Food.id, Food.name).where(Food.source == CATALOG_SOURCE, Food.created_by.is_(None)))).all()
    by_name = {r.name: r.id for r in rows}
    written = 0
    for entry in data:
        food_id = by_name.get(entry["food"])
        if food_id is None:
            continue
        await db.execute(delete(FoodPortion).where(FoodPortion.food_id == food_id))
        for p in entry["portions"]:
            db.add(FoodPortion(food_id=food_id, label=p["label"], grams=p["grams"], source=p["source"]))
            written += 1
    await db.commit()
    return written


async def portions_for(db: AsyncSession, food_ids: list[UUID]) -> dict[UUID, list[FoodPortion]]:
    """Typical portions per food, smallest first."""
    if not food_ids:
        return {}
    result = await db.execute(
        select(FoodPortion).where(FoodPortion.food_id.in_(food_ids)).order_by(FoodPortion.grams, FoodPortion.label)
    )
    out: dict[UUID, list[FoodPortion]] = {}
    for p in result.scalars().all():
        out.setdefault(p.food_id, []).append(p)
    return out
