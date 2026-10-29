import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, ForeignKey, String, TIMESTAMP, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class BusinessAccount(Base):
    __tablename__ = "business_accounts"
    __table_args__ = (
        UniqueConstraint("main_backend_business_id", name="uq_business_accounts_main_backend_business_id"),
        UniqueConstraint("gateway_bot_id", name="uq_business_accounts_gateway_bot_id"),
        UniqueConstraint("bot_tg_id", name="uq_business_accounts_bot_tg_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Уникальный идентификатор бизнес-аккаунта",
    )

    owner_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=False,
        index=True,
        comment="Владелец бизнес-аккаунта",
    )

    main_backend_business_id: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
        comment="ID бизнеса в Main Backend",
    )

    gateway_bot_id: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
        comment="ID бота в Gateway",
    )

    bot_tg_id: Mapped[int | None] = mapped_column(
        BigInteger,
        nullable=True,
        comment="Telegram ID бота, если Gateway вернул его",
    )

    bot_username: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="Username бота для отображения",
    )

    business_name: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="Snapshot названия бизнеса для списка",
    )

    status: Mapped[str] = mapped_column(
        String(64),
        default="provisioning",
        nullable=False,
        comment="Статус бизнес-аккаунта",
    )

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время создания связки",
    )

    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время последнего обновления",
    )

    owner = relationship("User", back_populates="business_accounts")

    subscriptions = relationship(
        "Subscription",
        back_populates="business_account",
        cascade="all, delete-orphan",
    )

    payments = relationship(
        "Payment",
        back_populates="business_account",
        foreign_keys="Payment.business_account_id",
        cascade="all, delete-orphan",
    )

    onboarding_sessions = relationship(
        "OnboardingSession",
        back_populates="business_account",
        foreign_keys="OnboardingSession.business_account_id",
        cascade="all, delete-orphan",
    )
