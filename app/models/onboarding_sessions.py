import uuid
from datetime import datetime, time, timezone
from typing import Optional

from sqlalchemy import BigInteger, ForeignKey, String, Time, Integer, TIMESTAMP, JSON, Index
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class OnboardingSession(Base):
    """Модель онбординг-сессии для подключения бизнеса."""

    __tablename__ = "onboarding_sessions"
    __table_args__ = (
        Index("ix_onboarding_sessions_user_id", "user_id"),
        Index("ix_onboarding_sessions_business_account_id", "business_account_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Уникальный идентификатор сессии онбординга",
    )

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=True,
        comment="Ссылка на пользователя, создавшего сессию",
    )

    business_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("business_accounts.id"),
        nullable=True,
        comment="Связанный бизнес-аккаунт, если он уже создан",
    )

    owner_tg_id: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        comment="Telegram ID владельца бизнеса",
    )

    business_name: Mapped[str] = mapped_column(
        String,
        nullable=False,
        comment="Название бизнеса",
    )

    working_hours_start: Mapped[time] = mapped_column(
        Time,
        nullable=False,
        comment="Начало рабочего дня (HH:MM)",
    )
    working_hours_end: Mapped[time] = mapped_column(
        Time,
        nullable=False,
        comment="Конец рабочего дня (HH:MM)",
    )

    weekend_days: Mapped[list[int]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        comment="Дни недели, в которые бизнес не работает (0=Пн, 6=Вс)",
    )

    plan: Mapped[str] = mapped_column(
        String,
        nullable=False,
        comment="Выбранный тарифный план",
    )

    status: Mapped[str] = mapped_column(
        String,
        nullable=False,
        comment="Текущий статус онбординга",
    )

    current_step: Mapped[str | None] = mapped_column(
        String(128),
        nullable=True,
        comment="Текущий шаг flow для восстановления сессии",
    )

    business_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        nullable=True,
        comment="ID бизнеса в Main Backend (заполняется после создания)",
    )

    bot_id: Mapped[Optional[int]] = mapped_column(
        BigInteger,
        nullable=True,
        comment="Telegram ID бота (заполняется после регистрации)",
    )

    payment_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("payments.id"),
        nullable=True,
        comment="ID платежа (заполняется после создания платежа)",
    )

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время создания сессии",
    )

    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время последнего обновления",
    )

    completed_at: Mapped[Optional[datetime]] = mapped_column(
        TIMESTAMP,
        nullable=True,
        comment="Время завершения онбординга",
    )

    user = relationship("User", back_populates="onboarding_sessions")
    business_account = relationship("BusinessAccount", back_populates="onboarding_sessions")
    payments = relationship(
        "Payment",
        back_populates="onboarding_session",
        foreign_keys="Payment.onboarding_id",
    )