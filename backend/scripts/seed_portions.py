"""Load typical portion weights (app/data/food_portions.json) for catalog foods. Idempotent.
Usage: docker compose exec api python -m scripts.seed_portions (after scripts.seed_swiss_foods).
"""
import asyncio

from app.database import async_session
from app.services.portion_service import load_portions


async def main() -> None:
    async with async_session() as db:
        print(f"{await load_portions(db)} portions loaded")


if __name__ == "__main__":
    asyncio.run(main())
