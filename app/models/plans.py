import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import Boolean, Integer, Numeric, String, TIMESTAMP
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class Plan(Base):
    __tablename__ = "plans"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Уникальный идентификатор тарифа",
    )

    code: Mapped[str] = mapped_column(
        String(128),
        unique=True,
        nullable=False,
        index=True,
        comment="Уникальный код тарифа",
    )

    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        comment="Человеко-читаемое название тарифа",
    )

    price: Mapped[Decimal] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        comment="Цена тарифа",
    )

    currency: Mapped[str] = mapped_column(
        String(8),
        default="RUB",
        nullable=False,
        comment="Валюта тарифа",
    )

    duration_days: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        comment="Длительность тарифа в днях",
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
        comment="Показывается ли тариф в продаже",
    )

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время создания тарифа",
    )

    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время последнего обновления",
    )

    subscriptions = relationship(
        "Subscription",
        back_populates="plan",
        cascade="all, delete-orphan",
    )
