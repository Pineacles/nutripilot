from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user_jwt_or_api_key
from app.database import get_db
from app.models.food import Food
from app.models.food_log import FoodLog
from app.models.food_serving import FoodServing
from app.models.nutrient import Nutrient
from app.models.user import User
from app.schemas.food import (
    FoodClone,
    FoodCorrectionUpdate,
    FoodCreate,
    FoodResponse,
    FoodSearchResult,
    FoodUpdate,
    NutrientData,
    PortionResponse,
    ServingCreate,
    ServingResponse,
)
from app.services import barcode_service, dish_service, food_service, portion_service

router = APIRouter(prefix="/api/foods", tags=["foods"])


def _food_to_response(food, user: User, servings: list | None = None, portions: list | None = None) -> FoodResponse:
    nutrients = None
    if food.nutrients:
        nutrients = NutrientData.model_validate(food.nutrients, from_attributes=True)
    is_mine = food.created_by is not None and food.created_by == user.id
    return FoodResponse(
        id=food.id,
        name=food.name,
        barcode=food.barcode,
        source=food.source,
        serving_size_g=food.serving_size_g,
        serving_label=food.serving_label,
        nutrients=nutrients,
        private=food.private,
        is_mine=is_mine,
        editable=is_mine,
        servings=None if servings is None else [ServingResponse.model_validate(sv) for sv in servings],
        portions=None if portions is None else [PortionResponse.model_validate(p) for p in portions],
    )


@router.get(
    "/search",
    response_model=list[FoodSearchResult],
    summary="Search foods",
    description=(
        "Search the food database by name. Returns up to `limit` results (default 10, max 50).\n\n"
        "For queries ≥ 2 characters, automatically falls back to OpenFoodFacts if local results are sparse.\n\n"
        "**Use this before logging** to find the food_id, or to check if a food exists before creating it.\n\n"
        "Returns: id, name, barcode, kcal, protein, source, private, serving_size_g, serving_label, typical "
        "`portions` (catalog foods, with their source) and your own named `servings`, smallest first. "
        "Your own private foods and dishes are included; other users' private foods never are."
    ),
)
async def search_foods(
    q: str = Query(..., min_length=1),
    limit: int = Query(10, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    if len(q) >= 2:
        results = await food_service.search_foods_with_fallback(db, q, user.id, limit)
    else:
        results = await food_service.search_foods(db, q, user.id, limit)
    return await food_service.with_portions(db, results, user.id)


@router.get(
    "/barcode/{code}",
    response_model=FoodResponse,
    summary="Look up food by barcode",
    description=(
        "Find a food by its barcode (EAN/UPC). Returns full food details with all nutrient data.\n\n"
        "**Errors:** `404 BARCODE_NOT_FOUND` if no food matches. Its `reason` is `store_label` for a "
        "shop's own weighed or price label (EAN-13 starting with 2), `misread` for a wrong check digit, "
        "else null."
    ),
)
async def get_by_barcode(
    code: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    food = await barcode_service.lookup_barcode(db, code, user.id)
    if food is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "detail": "Food not found for barcode", "code": "BARCODE_NOT_FOUND", "barcode": code,
                # "store_label" (a shop's weighed/price label), "misread" (bad check digit) or null
                "reason": barcode_service.barcode_problem(code.strip()),
            },
        )
    return _food_to_response(food, user, await food_service.user_servings(db, user.id, food.id),
                             (await portion_service.portions_for(db, [food.id])).get(food.id, []))


@router.get(
    "/{food_id}",
    response_model=FoodResponse,
    summary="Get a food by id",
    description=(
        "Full food details: per-100 g `nutrients`, `source`, `private`, serving size and label, and your own "
        "named `servings`, and typical `portions` (catalog foods, with their source). Declared after `/search` and `/barcode/{code}`, which keep their meaning.\n\n"
        "**Errors:** `404 FOOD_NOT_FOUND` if the id doesn't exist or is another user's private food."
    ),
)
async def get_food(
    food_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    food = await food_service.get_food_by_id(db, food_id, user.id)
    if food is None:
        raise HTTPException(status_code=404, detail={"code": "FOOD_NOT_FOUND"})
    return _food_to_response(food, user, await food_service.user_servings(db, user.id, food.id),
                             (await portion_service.portions_for(db, [food.id])).get(food.id, []))


@router.post(
    "",
    response_model=FoodResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new food",
    description=(
        "Add a new food to the database with its nutrient profile (per 100g).\n\n"
        "**Required:** `name`, `nutrients` (at minimum provide `kcal`).\n\n"
        "**Optional:** `barcode` (4-50 chars), `serving_size_g`, `serving_label` (e.g. '1 slice', '1 cup'), "
        "`private` (default false; true = only you can find, log or clone it), "
        "`source` (`manual` default, or `ai_estimate` for values you estimated yourself, e.g. from a meal photo).\n\n"
        "**Nutrient fields (all per 100g, or per 100ml for drinks, never per serving, can or bottle):**\n"
        "- Macros: kcal, protein, carbs, sugar, fiber, fat, sat_fat, salt, alcohol, caffeine_mg\n"
        "- Micros: calcium, potassium, omega3, zinc, vit_d, vit_k2, vit_c, magnesium, b12, iron\n\n"
        "**Use this when a food doesn't exist in the database** (e.g. after a failed search or barcode lookup). "
        "Get nutrient values from the food packaging or a reliable source. Labels often give a value per can "
        "or per serving: divide to per 100g/100ml first (caffeine: 160 mg in a 500 ml can is `caffeine_mg` 32)."
    ),
)
async def create_food(
    body: FoodCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    try:
        food = await food_service.create_food(db, body, source=body.source, created_by=user.id)
    except IntegrityError as err:
        await db.rollback()
        raise _barcode_taken(body.barcode) from err
    return _food_to_response(food, user)


def _barcode_taken(barcode: str | None) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={"code": "BARCODE_EXISTS", "detail": "Another food already has this barcode", "barcode": barcode},
    )


def _assert_food_writable(food: Food, user: User) -> None:
    """Enforce food ownership for mutating operations.

    - Official/curated food (created_by IS NULL): 403 FOOD_READ_ONLY.
    - Another user's private food: 404 FOOD_NOT_FOUND (its existence is not revealed).
    - Food owned by another user: 403 NOT_FOOD_OWNER.
    - Food owned by the current user: allowed.
    """
    if food.created_by is None:
        raise HTTPException(
            status_code=403,
            detail={"code": "FOOD_READ_ONLY", "detail": "Official foods can't be edited: clone it to customize"},
        )
    if food.created_by != user.id:
        if food.private:
            raise HTTPException(status_code=404, detail={"code": "FOOD_NOT_FOUND"})
        raise HTTPException(
            status_code=403,
            detail={"code": "NOT_FOOD_OWNER", "detail": "You can only edit foods you created"},
        )


@router.post(
    "/{food_id}/clone",
    response_model=FoodResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Clone a food into an editable personal copy",
    description=(
        "Create a personal, editable copy of any food (including official/curated foods). "
        "The copy includes the full nutrient profile, is owned by you, and can be edited or deleted. "
        "Provide an optional `name`; otherwise the original name is suffixed with ' (custom)'.\n\n"
        "A clone of a private food stays private.\n\n"
        "**Errors:** `404 FOOD_NOT_FOUND` if the source food doesn't exist or is another user's private food."
    ),
)
async def clone_food(
    food_id: UUID,
    body: FoodClone | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    food = await food_service.get_food_by_id(db, food_id, user.id)
    if food is None:
        raise HTTPException(status_code=404, detail={"code": "FOOD_NOT_FOUND"})
    clone = await food_service.clone_food(db, food, owner_id=user.id, name=body.name if body else None)
    return _food_to_response(clone, user)


@router.patch(
    "/barcode/{barcode}/correction",
    response_model=FoodResponse,
    summary="Correct food values by barcode",
    description=(
        "Update serving size, label, name, or nutrient values for a food identified by barcode.\n\n"
        "This is the sanctioned correction path for official/cached foods (created_by IS NULL).\n\n"
        "**Errors:** `404 FOOD_NOT_FOUND` if no food matches the barcode; "
        "`403 NOT_FOOD_OWNER` if the food is another user's own food."
    ),
)
async def correct_food_by_barcode(
    barcode: str,
    body: FoodCorrectionUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    existing = await food_service.get_food_by_barcode(db, barcode, user.id)
    if existing is None:
        # Nothing visible under this barcode (another user's private food counts as nothing).
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "FOOD_NOT_FOUND", "detail": "Food not found for barcode", "barcode": barcode},
        )
    if existing.created_by is not None and existing.created_by != user.id:
        # Official foods are corrected for everyone; someone else's own food is theirs to fix.
        raise HTTPException(
            status_code=403,
            detail={"code": "NOT_FOOD_OWNER", "detail": "This food belongs to another user"},
        )
    food = await food_service.correct_food_by_barcode(db, barcode, body, user.id)
    if food is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "FOOD_NOT_FOUND", "detail": "Food not found for barcode", "barcode": barcode},
        )
    return _food_to_response(food, user)


@router.put(
    "/{food_id}",
    response_model=FoodResponse,
    summary="Update a food",
    description=(
        "Update any field on a food you own. Only send the fields you want to change.\n\n"
        "Nutrients can be partially updated: only the nutrient fields you include will be changed.\n\n"
        "**Errors:** `404 FOOD_NOT_FOUND`; `403 FOOD_READ_ONLY` for official foods (clone it first); "
        "`403 NOT_FOOD_OWNER` for foods owned by another user (`404` if that food is private).\n\n"
        "Send `private: false` to share a private food, `true` to hide it again. A dish cannot be made "
        "public while it has private components (`422 PRIVATE_COMPONENT`)."
    ),
)
async def update_food(
    food_id: UUID,
    body: FoodUpdate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    result = await db.execute(select(Food).where(Food.id == food_id))
    food = result.scalar_one_or_none()
    if food is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "FOOD_NOT_FOUND"},
        )
    _assert_food_writable(food, user)
    data = body.model_dump(exclude_unset=True)
    nutrients_data = data.pop("nutrients", None)
    if data.get("name", "") is None:
        del data["name"]  # a food always has a name; null means "leave it"
    if data.get("private", False) is None:
        del data["private"]
    if data.get("private") is False and food.private and food.source == "dish":
        await dish_service.assert_components_public(db, food.id)
    if data.get("private", food.private) and data.get("barcode", food.barcode):
        raise HTTPException(
            status_code=422,
            detail={"code": "PRIVATE_BARCODE", "detail": "A private food cannot have a barcode"},
        )
    for field, value in data.items():
        setattr(food, field, value)
    if nutrients_data is not None:
        if food.nutrients is None:
            # Foods made without numbers (rare) get their first values here instead of losing them.
            food.nutrients = Nutrient(food_id=food.id)
        for field, value in nutrients_data.items():
            setattr(food.nutrients, field, value)
    try:
        await db.commit()
    except IntegrityError as err:
        await db.rollback()
        raise _barcode_taken(data.get("barcode")) from err
    await db.refresh(food)
    return _food_to_response(food, user)


@router.delete(
    "/{food_id}",
    status_code=204,
    summary="Delete a food",
    description=(
        "Permanently remove a food you own.\n\n"
        "**Errors:** `404 FOOD_NOT_FOUND`; `403 FOOD_READ_ONLY` for official foods; "
        "`403 NOT_FOOD_OWNER` for foods owned by another user; "
        "`409 FOOD_IN_USE` if the food is referenced by any food logs "
        "(delete the logs first, or update them to point to a different food), or if it is a component of a dish."
    ),
)
async def delete_food(
    food_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    result = await db.execute(select(Food).where(Food.id == food_id))
    food = result.scalar_one_or_none()
    if food is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "FOOD_NOT_FOUND"},
        )
    _assert_food_writable(food, user)
    # Check if any food logs reference this food
    ref_result = await db.execute(select(FoodLog.id).where(FoodLog.food_id == food_id).limit(1))
    if ref_result.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=409,
            detail={"code": "FOOD_IN_USE", "detail": "Cannot delete food that is referenced by food logs"},
        )
    if await dish_service.is_component(db, food_id):
        raise HTTPException(
            status_code=409,
            detail={"code": "FOOD_IN_USE", "detail": "Cannot delete food that is a component of a dish"},
        )
    await db.delete(food)
    await db.commit()


@router.post(
    "/{food_id}/servings",
    response_model=ServingResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Add a named serving to a food",
    description=(
        "Add a personal portion such as `slice` = 30 g to any food (official foods too, nothing global changes). "
        "Log with it by passing `serving_id` and `servings` to `POST /api/agent/log/food`.\n\n"
        "**Errors:** `404 FOOD_NOT_FOUND` (also for another user's private food), `409 SERVING_EXISTS` if this food already has a serving with that name."
    ),
)
async def add_serving(
    food_id: UUID,
    body: ServingCreate,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    food = await food_service.get_food_by_id(db, food_id, user.id)
    if food is None:
        raise HTTPException(status_code=404, detail={"code": "FOOD_NOT_FOUND"})
    taken = {sv.label.lower() for sv in await food_service.user_servings(db, user.id, food_id)}
    if body.label.lower() in taken:
        raise HTTPException(status_code=409, detail={"code": "SERVING_EXISTS", "label": body.label})
    serving = FoodServing(food_id=food_id, user_id=user.id, label=body.label, grams=body.grams)
    db.add(serving)
    try:
        await db.commit()
    except IntegrityError as err:
        await db.rollback()
        raise HTTPException(status_code=409, detail={"code": "SERVING_EXISTS", "label": body.label}) from err
    await db.refresh(serving)
    return serving


@router.delete(
    "/{food_id}/servings/{serving_id}",
    status_code=204,
    summary="Remove a named serving",
    description="Past logs keep their amount and name. **Errors:** `404 SERVING_NOT_FOUND`.",
)
async def delete_serving(
    food_id: UUID,
    serving_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user_jwt_or_api_key),
):
    result = await db.execute(
        select(FoodServing).where(
            FoodServing.id == serving_id, FoodServing.food_id == food_id, FoodServing.user_id == user.id
        )
    )
    serving = result.scalar_one_or_none()
    if serving is None:
        raise HTTPException(status_code=404, detail={"code": "SERVING_NOT_FOUND"})
    await db.delete(serving)
    await db.commit()
