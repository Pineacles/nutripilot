from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.food import Food
from app.models.food_serving import FoodServing
from app.models.nutrient import Nutrient
from app.schemas.food import FoodCorrectionUpdate, FoodCreate, NutrientData


async def create_food(
    db: AsyncSession, data: FoodCreate, source: str = "manual", created_by: UUID | None = None
) -> Food:
    # "7 627536694478" and "7627536694478" are the same pack: store one spelling so the unique
    # barcode constraint catches the twin instead of saving a duplicate food.
    barcode = "".join(data.barcode.split()) if data.barcode else data.barcode
    food = Food(name=data.name, barcode=barcode, source=source,
                serving_size_g=data.serving_size_g, serving_label=data.serving_label,
                created_by=created_by, private=data.private)
    db.add(food)
    await db.flush()

    nutrient = Nutrient(food_id=food.id, **data.nutrients.model_dump())
    db.add(nutrient)
    await db.commit()
    await db.refresh(food)
    return food


# Nutrient columns copied when cloning a food (everything except the food_id PK).
_NUTRIENT_FIELDS = [
    "kcal", "protein", "carbs", "sugar", "fiber", "fat", "sat_fat", "salt",
    "calcium", "potassium", "omega3", "zinc", "vit_d", "vit_k2", "vit_c",
    "magnesium", "b12", "iron", "alcohol", "caffeine_mg",
]


async def clone_food(db: AsyncSession, source_food: Food, owner_id: UUID, name: str | None = None) -> Food:
    """Copy a food (and its nutrient row) into a new user-owned manual food.

    The clone drops the barcode (unique) and is owned by ``owner_id`` so the
    user can edit it freely without touching the shared/official original.
    """
    clone = Food(
        name=name or f"{source_food.name[:246]} (custom)",
        barcode=None,
        source="manual",
        serving_size_g=source_food.serving_size_g,
        serving_label=source_food.serving_label,
        created_by=owner_id,
        private=source_food.private,
    )
    db.add(clone)
    await db.flush()

    src_n = source_food.nutrients
    nutrient_values = {f: getattr(src_n, f, None) for f in _NUTRIENT_FIELDS} if src_n else {}
    db.add(Nutrient(food_id=clone.id, **nutrient_values))
    await db.commit()
    await db.refresh(clone)
    return clone


async def create_food_from_external(
    db: AsyncSession, name: str, barcode: str | None, source: str, nutrients: NutrientData,
    serving_size_g: float | None = None, serving_label: str | None = None,
) -> Food:
    # Outside databases have no length limits; the columns do.
    food = Food(name=name.strip()[:255] or "Unknown", barcode=barcode, source=source,
                serving_size_g=serving_size_g, serving_label=serving_label[:100] if serving_label else None)
    db.add(food)
    await db.flush()

    nutrient = Nutrient(food_id=food.id, **nutrients.model_dump())
    db.add(nutrient)
    await db.commit()
    await db.refresh(food)
    return food


def visible_to(user_id: UUID):
    """WHERE clause: foods this user may see (public ones, and their own private ones)."""
    return or_(Food.private.is_(False), Food.created_by == user_id)


async def search_foods(db: AsyncSession, query: str, user_id: UUID, limit: int = 10) -> list[dict]:
    # Use pg_trgm similarity on PostgreSQL; fall back to LIKE on other dialects (e.g. SQLite in tests)
    dialect_name = db.bind.dialect.name if hasattr(db, "bind") and db.bind else ""
    try:
        raw = await db.get_bind()
        dialect_name = raw.dialect.name
    except Exception:
        pass

    if dialect_name == "sqlite":
        stmt = (
            select(
                Food.id,
                Food.name,
                Food.barcode,
                Nutrient.kcal,
                Nutrient.protein,
                Food.serving_size_g,
                Food.serving_label,
                Food.source,
                Food.private,
            )
            .outerjoin(Nutrient, Food.id == Nutrient.food_id)
            .where(Food.name.ilike(f"%{query}%"), visible_to(user_id))
            .order_by(Food.name.asc())
            .limit(limit)
        )
    else:
        stmt = (
            select(
                Food.id,
                Food.name,
                Food.barcode,
                Nutrient.kcal,
                Nutrient.protein,
                Food.serving_size_g,
                Food.serving_label,
                Food.source,
                Food.private,
            )
            .outerjoin(Nutrient, Food.id == Nutrient.food_id)
            .where(func.similarity(Food.name, query) > 0.1, visible_to(user_id))
            .order_by(func.similarity(Food.name, query).desc())
            .limit(limit)
        )
    result = await db.execute(stmt)
    rows = result.all()
    return [
        {"id": r.id, "name": r.name, "barcode": r.barcode, "kcal": r.kcal, "protein": r.protein,
         "serving_size_g": r.serving_size_g, "serving_label": r.serving_label,
         "source": r.source, "private": r.private}
        for r in rows
    ]


async def search_foods_with_fallback(db: AsyncSession, query: str, user_id: UUID, limit: int = 10) -> list[dict]:
    """Search local DB first, then fall back to OpenFoodFacts if few results."""
    local_results = await search_foods(db, query, user_id, limit)

    if len(local_results) >= 3 or len(query) < 2:
        return local_results

    # Fetch from OpenFoodFacts to supplement results
    from app.external.openfoodfacts import search_by_text

    off_results = await search_by_text(query, limit=limit - len(local_results))

    # Deduplicate: skip OFF results whose name already appears in local results
    local_names = {r["name"].lower() for r in local_results}
    for item in off_results:
        if item["name"].lower() not in local_names:
            # OFF results don't have an id in our DB, set id to None
            local_results.append({
                "id": None,
                "name": item["name"],
                "barcode": item.get("barcode"),
                "kcal": item.get("kcal"),
                "protein": item.get("protein"),
                "source": "openfoodfacts",
                "private": False,
                "serving_size_g": item.get("serving_size_g"),
                "serving_label": item.get("serving_label"),
            })

    return local_results[:limit]


async def get_food_by_barcode(db: AsyncSession, barcode: str, user_id: UUID | None = None) -> Food | None:
    """The food with this barcode. With ``user_id``, another user's private food counts as absent."""
    stmt = select(Food).where(Food.barcode == barcode)
    if user_id is not None:
        stmt = stmt.where(visible_to(user_id))
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def get_food_by_id(db: AsyncSession, food_id: UUID, user_id: UUID | None = None) -> Food | None:
    """The food with this id. With ``user_id``, another user's private food counts as absent
    (callers answer 404, never 403, so its existence is not revealed). Without it nothing is
    filtered: only for rows that already belong to the caller, such as their own food logs."""
    stmt = select(Food).where(Food.id == food_id)
    if user_id is not None:
        stmt = stmt.where(visible_to(user_id))
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def correct_food_by_barcode(
    db: AsyncSession, barcode: str, data: FoodCorrectionUpdate, user_id: UUID
) -> Food | None:
    food = await get_food_by_barcode(db, barcode)
    if food is None:
        return None

    if data.serving_size_g is not None:
        food.serving_size_g = data.serving_size_g
    if data.serving_label is not None:
        food.serving_label = data.serving_label
    if data.name is not None:
        food.name = data.name

    if data.nutrients is not None:
        nutrient = food.nutrients
        if nutrient is None:
            nutrient = Nutrient(food_id=food.id)
            db.add(nutrient)
            await db.flush()

        nutrient_data = data.nutrients.model_dump(exclude_unset=True)
        for field in _NUTRIENT_FIELDS:
            if field in nutrient_data:
                setattr(nutrient, field, nutrient_data[field])

    food.corrected_at = datetime.now(UTC)
    food.corrected_by = user_id

    await db.commit()
    await db.refresh(food)
    return food


async def with_portions(db: AsyncSession, results: list[dict], user_id: UUID) -> list[dict]:
    """Adds the typical portions and this user's own servings to search results that have an id."""
    from app.services.portion_service import portions_for

    ids = [r["id"] for r in results if r.get("id")]
    if not ids:
        return results
    typical = await portions_for(db, ids)
    own = await db.execute(
        select(FoodServing)
        .where(FoodServing.user_id == user_id, FoodServing.food_id.in_(ids))
        .order_by(FoodServing.grams, FoodServing.label)
    )
    mine: dict = {}
    for sv in own.scalars().all():
        mine.setdefault(sv.food_id, []).append({"id": sv.id, "label": sv.label, "grams": sv.grams})
    for r in results:
        if r.get("id"):
            r["portions"] = [{"label": p.label, "grams": p.grams, "source": p.source} for p in typical.get(r["id"], [])]
            r["servings"] = mine.get(r["id"], [])
    return results


async def user_servings(db: AsyncSession, user_id: UUID, food_id: UUID) -> list[FoodServing]:
    """Extra named servings this user added to a food, smallest first."""
    result = await db.execute(
        select(FoodServing)
        .where(FoodServing.user_id == user_id, FoodServing.food_id == food_id)
        .order_by(FoodServing.grams, FoodServing.label)
    )
    return list(result.scalars().all())
