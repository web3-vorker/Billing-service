import uuid
from datetime import datetime, timezone

from sqlalchemy import Index, Integer, JSON, String, Text, TIMESTAMP, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        UniqueConstraint("event_id", name="uq_outbox_events_event_id"),
        Index(
            "ix_outbox_events_pending",
            "published_at",
            "next_attempt_at",
            "locked_until",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Внутренний идентификатор записи outbox",
    )

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        default=uuid.uuid4,
        comment="Уникальный идентификатор события для дедупликации",
    )

    event_type: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        comment="Тип события",
    )

    aggregate_type: Mapped[str] = mapped_column(
        String(64),
        nullable=True,
        comment="Тип сущности, породившей событие",
    )

    aggregate_id: Mapped[str] = mapped_column(
        String(255),
        nullable=True,
        comment="Идентификатор сущности, породившей событие",
    )

    payload: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
        comment="Данные события для публикации",
    )

    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        comment="Время создания события",
    )

    published_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP,
        nullable=True,
        comment="Время успешной публикации события",
    )

    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        comment="Количество попыток публикации",
    )

    next_attempt_at: Mapped[datetime] = mapped_column(
        TIMESTAMP,
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        comment="Время, раньше которого повторная публикация не выполняется",
    )

    locked_until: Mapped[datetime | None] = mapped_column(
        TIMESTAMP,
        nullable=True,
        comment="Срок блокировки записи обработчиком",
    )

    last_error: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        comment="Последняя ошибка публикации",
    )
