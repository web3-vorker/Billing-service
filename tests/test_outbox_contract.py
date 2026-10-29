from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.base import Base
from app.models.outbox_events import OutboxEvent
from app.redis import event_worker
from app.redis.events import OnboardingEventPublisher


class RecoveringRedis:
    def __init__(self) -> None:
        self.failed_once = False
        self.published: list[tuple[str, dict[str, str]]] = []

    async def xadd(self, stream: str, fields: dict[str, str]) -> str:
        if not self.failed_once:
            self.failed_once = True
            raise RedisError("queue temporarily unavailable")
        self.published.append((stream, fields))
        return f"{len(self.published)}-0"


@pytest_asyncio.fixture
async def outbox_session_factory(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[async_sessionmaker]:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'outbox-contract.db'}"
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(event_worker, "new_session", session_factory)
    try:
        yield session_factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_persisted_outbox_event_reaches_queue_after_temporary_outage(
    outbox_session_factory: async_sessionmaker,
) -> None:
    event_id = uuid4()
    payload = {
        "event": "onboarding.completed",
        "type": "initial",
        "owner_tg_id": "123",
        "payment_id": "payment-1",
    }
    async with outbox_session_factory() as session:
        session.add(
            OutboxEvent(
                event_id=event_id,
                event_type="onboarding.completed",
                aggregate_type="onboarding",
                aggregate_id="onboarding-1",
                payload=payload,
            )
        )
        await session.commit()

    redis = RecoveringRedis()
    publisher = OnboardingEventPublisher(redis)  # type: ignore[arg-type]

    await event_worker.outbox_publisher(publisher)

    assert redis.failed_once
    assert len(redis.published) == 1
    stream, fields = redis.published[0]
    assert stream == "payment_events"
    assert fields == {**payload, "event_id": str(event_id)}

    async with outbox_session_factory() as session:
        persisted_event = await session.scalar(
            select(OutboxEvent).where(OutboxEvent.event_id == event_id)
        )

    assert persisted_event is not None
    assert persisted_event.published_at is not None
