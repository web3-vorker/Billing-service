import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import BigInteger, ForeignKey, Index, Numeric, String, TIMESTAMP, text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base


class Payment(Base):
    """Модель платежа для оплаты подключения и продления подписки."""

    __tablename__ = "payments"

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_payments_idempotency_key"),
        Index(
            "uq_payments_one_active_per_onboarding",
            "onboarding_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'processing')"),
            sqlite_where=text("status IN ('pending', 'processing')"),
        ),
        Index(
            "uq_payments_one_active_renewal_per_subscription",
            "subscription_id",
            unique=True,
            postgresql_where=text(
                "payment_type = 'renewal' AND status IN ('pending', 'processing')"
            ),
            sqlite_where=text(
                "payment_type = 'renewal' AND status IN ('pending', 'processing')"
            ),
        ),
        Index("ix_payments_user_id", "user_id"),
        Index("ix_payments_business_account_id", "business_account_id"),
        Index("ix_payments_subscription_id", "subscription_id"),
        Index("ix_payments_onboarding_id", "onboarding_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Внутренний идентификатор платежа",
    )

    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id"),
        nullable=True,
        comment="Пользователь, которому принадлежит платёж",
    )

    business_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("business_accounts.id"),
        nullable=True,
        comment="Бизнес-аккаунт, связанный с оплатой",
    )

    subscription_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("subscriptions.id"),
        nullable=True,
        comment="Подписка, к которой относится платёж",
    )

    onboarding_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("onboarding_sessions.id"),
        nullable=True,
        comment="ID онбординг-сессии для совместимости с текущим flow",
    )

    provider: Mapped[str] = mapped_column(
        String,
        nullable=False,
        comment="Платёжный провайдер (yookassa)",
    )

    provider_payment_id: Mapped[Optional[str]] = mapped_column(
        String,
        unique=True,
        nullable=True,
        comment="ID платежа у провайдера",
    )

    idempotency_key: Mapped[Optional[str]] = mapped_column(
        String(255),
        unique=True,
        nullable=True,
        comment="Ключ идемпотентности для повторной обработки",
    )

    payment_type: Mapped[str] = mapped_column(
        String(32),
        default="initial",
        nullable=False,
        comment="Тип платежа: initial/renewal/upgrade",
    )

    confirmation_url: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
        comment="URL для продолжения оплаты в провайдере",
    )

    amount: Mapped[float] = mapped_column(
        Numeric(12, 2),
        nullable=False,
        comment="Сумма платежа",
    )

    currency: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
        comment="Валюта платежа (RUB)",
    )

    status: Mapped[str] = mapped_column(
        String(32),
        default="pending",
        nullable=False,
        comment="Внутренний статус платежа (pending/succeeded/canceled/failed)",
    )

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время создания платежа",
    )

    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
        comment="Время последнего обновления",
    )

    paid_at: Mapped[Optional[datetime]] = mapped_column(
        TIMESTAMP,
        nullable=True,
        comment="Время успешной оплаты",
    )

    attempts: Mapped[int] = mapped_column(
        default=0,
        nullable=False,
        comment="Количество попыток обработки платежа",
    )

    error_message: Mapped[Optional[str]] = mapped_column(
        String,
        nullable=True,
        comment="Сообщение об ошибке при неудачной оплате",
    )

    user = relationship("User", back_populates="payments")
    business_account = relationship("BusinessAccount", back_populates="payments")
    subscription = relationship("Subscription", back_populates="payments")
    onboarding_session = relationship(
        "OnboardingSession",
        back_populates="payments",
        foreign_keys=[onboarding_id],
    )