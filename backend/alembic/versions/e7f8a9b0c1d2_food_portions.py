"""Typical portions of catalog foods

Revision ID: e7f8a9b0c1d2
Revises: c4d5e6f7a8b9
Create Date: 2026-12-06 19:00:00.000000

food_portions holds typical portion weights of official foods ("1 small croissant" = 42 g)
with their source, read-only for everyone. The rows for catalog foods already present are
loaded here from app/data/food_portions.json; scripts.seed_portions loads them again later.
"""
import json
import uuid
from collections.abc import Sequence
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = 'e7f8a9b0c1d2'
down_revision: str | None = 'c4d5e6f7a8b9'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DATA = Path(__file__).resolve().parents[2] / "app" / "data" / "food_portions.json"


def upgrade() -> None:
    portions = op.create_table(
        'food_portions',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('food_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('foods.id', ondelete='CASCADE'), nullable=False),
        sa.Column('label', sa.String(60), nullable=False),
        sa.Column('grams', sa.Float(), nullable=False),
        sa.Column('source', sa.String(160), nullable=False),
        sa.UniqueConstraint('food_id', 'label', name='uq_food_portions_food_label'),
    )
    op.create_index('idx_food_portions_food', 'food_portions', ['food_id'])
    conn = op.get_bind()
    ids = {name: fid for fid, name in conn.execute(
        sa.text("SELECT id, name FROM foods WHERE source = 'swiss_db' AND created_by IS NULL"))}
    rows = []
    for entry in json.loads(DATA.read_text(encoding="utf-8")):
        food_id = ids.get(entry["food"])
        if food_id is None:
            continue
        rows += [{"id": uuid.uuid4(), "food_id": food_id, "label": p["label"], "grams": p["grams"], "source": p["source"]}
                 for p in entry["portions"]]
    if rows:
        op.bulk_insert(portions, rows)


def downgrade() -> None:
    op.drop_index('idx_food_portions_food', table_name='food_portions')
    op.drop_table('food_portions')
