import uuid

from sqlalchemy import Float, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class FoodPortion(Base):
    """A typical portion of an official food ("1 small croissant" = 42 g), with where the weight
    comes from. Read-only for everyone; loaded from app/data/food_portions.json. A user's own
    named portions are FoodServing."""

    __tablename__ = "food_portions"
    __table_args__ = (
        UniqueConstraint("food_id", "label", name="uq_food_portions_food_label"),
        Index("idx_food_portions_food", "food_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    food_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("foods.id", ondelete="CASCADE"), nullable=False)
    label: Mapped[str] = mapped_column(String(60), nullable=False)
    grams: Mapped[float] = mapped_column(Float, nullable=False)
    source: Mapped[str] = mapped_column(String(160), nullable=False)
