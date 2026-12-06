"""Build app/data/food_portions.json: typical portion weights for Swiss DB foods.

Most weights come from the USDA FNDDS 2021-2023 portion table (public domain), matched by hand to
Swiss food names in scripts/portion_map.py; a few Swiss products (mini apero croissant, cervelat)
are added from their package weights. Labels that name a US brand or an odd unit are left out.

Usage: python -m scripts.build_portions /path/to/FoodData_Central_survey_food_csv_2024-10-31
(download from https://fdc.nal.usda.gov/download-datasets/, "Food and Nutrient Database for
Dietary Studies"). Then load it with scripts.seed_portions (new installs get it from the migration).
"""
import csv
import json
import re
import sys
from pathlib import Path

from scripts.portion_map import MAP

SOURCE = "USDA FNDDS 2021-2023 portion weights (public domain)"
OUT = Path(__file__).resolve().parent.parent / "app" / "data" / "food_portions.json"
SKIP = re.compile(
    r"quantity not specified|inch|cubic|guideline|^1 (oz|lb)|fl oz|tbsp|tsp|tablespoon|teaspoon|yields"
    r"|nabisco|keebler|pepperidge|girl scout|sunbelt|new trail|hawaiian|100 calorie|NS as to",
    re.I,
)
MINI_CROISSANT = ("1 mini apero croissant (Swiss, finger-sized)", 20,
                  "Coop Mini Schinkengipfeli 12 x 20 g (Open Food Facts 7624841036146)")
EXTRA = {
    "Ham croissant": [MINI_CROISSANT],
    "Croissant (average)": [MINI_CROISSANT],
    "Cervelat (Swiss sausage)": [("1 cervelat", 100, "Coop Naturaplan Cervelas 2 x 100 g (Open Food Facts 7624841541176)")],
}
MAX_PER_FOOD = 8


def build(fndds: Path) -> list[dict]:
    foods = {r["description"]: r["fdc_id"] for r in csv.DictReader(open(fndds / "food.csv", encoding="utf-8"))}
    portions: dict[str, list[tuple[str, float]]] = {}
    for r in csv.DictReader(open(fndds / "food_portion.csv", encoding="utf-8")):
        portions.setdefault(r["fdc_id"], []).append((r["portion_description"].strip(), float(r["gram_weight"] or 0)))
    out = []
    for swiss, usda in MAP.items():
        found = [(d, g) for d, g in portions.get(foods[usda], []) if g > 0 and not SKIP.search(d)]
        seen, keep = set(), []
        for d, g in sorted(found, key=lambda x: x[1]):
            if d.lower() not in seen:
                seen.add(d.lower())
                keep.append({"label": d[:60], "grams": round(g, 1), "source": SOURCE})
        out.append({"food": swiss, "portions": keep[:MAX_PER_FOOD]})
    for food, extra in EXTRA.items():
        entry = next((o for o in out if o["food"] == food), None)
        if entry is None:
            entry = {"food": food, "portions": []}
            out.append(entry)
        entry["portions"] = [{"label": lb, "grams": g, "source": s} for lb, g, s in extra] + entry["portions"]
    return [o for o in out if o["portions"]]


if __name__ == "__main__":
    data = build(Path(sys.argv[1]))
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(data)} foods, {sum(len(o['portions']) for o in data)} portions -> {OUT}")
