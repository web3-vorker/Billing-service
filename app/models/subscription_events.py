import uuid
from datetime import datetime, timezone

from sqlalchemy import ForeignKey, String, TIMESTAMP, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class SubscriptionEvent(Base):
    """Auditable, idempotent record of an applied subscription period change."""

    __tablename__ = "subscription_events"
    __table_args__ = (
        UniqueConstraint("payment_id", name="uq_subscription_events_payment_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    payment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("payments.id"),
        nullable=False,
    )
    subscription_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("subscriptions.id"),
        nullable=False,
        index=True,
    )
    event_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="renewal",
    )
    period_start: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        nullable=False,
    )
    period_end: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
