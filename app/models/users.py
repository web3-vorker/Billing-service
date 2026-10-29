import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, Boolean, String, TIMESTAMP, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("telegram_id", name="uq_users_telegram_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Уникальный идентификатор пользователя",
    )

    telegram_id: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        comment="Telegram numeric ID пользователя",
    )

    username: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="Telegram username для отображения",
    )

    first_name: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="Имя пользователя",
    )

    last_name: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="Фамилия пользователя",
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        nullable=False,
        comment="Активен ли пользователь",
    )

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время создания аккаунта",
    )

    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время последнего обновления",
    )

    last_seen_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP,
        nullable=True,
        comment="Время последней активности",
    )

    business_accounts = relationship(
        "BusinessAccount",
        back_populates="owner",
        cascade="all, delete-orphan",
    )

    onboarding_sessions = relationship(
        "OnboardingSession",
        back_populates="user",
        foreign_keys="OnboardingSession.user_id",
        cascade="all, delete-orphan",
    )

    payments = relationship(
        "Payment",
        back_populates="user",
        foreign_keys="Payment.user_id",
        cascade="all, delete-orphan",
    )
