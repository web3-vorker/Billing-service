import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, ForeignKey, Index, String, TIMESTAMP, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class Subscription(Base):
    """Подписка на тариф для бизнес-аккаунта."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("onboarding_id", name="uq_subscriptions_onboarding_id"),
        Index("ix_subscriptions_business_account_id", "business_account_id"),
        Index("ix_subscriptions_plan_id", "plan_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Идентификатор подписки",
    )

    business_account_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("business_accounts.id"),
        nullable=False,
        comment="ID бизнес-аккаунта, которому принадлежит подписка",
    )

    plan_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("plans.id"),
        nullable=False,
        comment="ID тарифа",
    )

    onboarding_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_sessions.id"),
        nullable=True,
        comment="Старая привязка к onboarding сессии для совместимости",
    )

    status: Mapped[str] = mapped_column(
        String(32),
        default="pending",
        nullable=False,
        comment="Статус подписки (pending/active/expired/canceled)",
    )

    started_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP,
        nullable=True,
        comment="Дата начала подписки",
    )

    current_period_start: Mapped[datetime | None] = mapped_column(
        TIMESTAMP,
        nullable=True,
        comment="Начало текущего платного периода",
    )

    current_period_end: Mapped[datetime | None] = mapped_column(
        TIMESTAMP,
        nullable=True,
        comment="Окончание текущего платного периода",
    )

    auto_renew: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
        comment="Автопродление подписки",
    )

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время создания записи",
    )

    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время последнего обновления",
    )

    business_account = relationship("BusinessAccount", back_populates="subscriptions")
    plan = relationship("Plan", back_populates="subscriptions")
    payments = relationship("Payment", back_populates="subscription")
