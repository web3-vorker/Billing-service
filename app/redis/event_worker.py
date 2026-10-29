import asyncio
from datetime import datetime, timedelta, timezone

from redis.exceptions import RedisError
from sqlalchemy import select

from app.models.outbox_events import OutboxEvent
from app.db.session import new_session
from app.redis.events import OnboardingEventPublisher
from app.utils.logger import logger
from app.utils.retry_deco import retry_on_exception


async def publish_outbox_event(
    publisher: OnboardingEventPublisher,
    event: OutboxEvent,
) -> None:
    """Публикует событие из таблицы outbox_events в очередь."""

    retry_was_scheduled = False

    async def _schedule_retry(delay: float, exc: Exception) -> None:
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
        event.next_attempt_at = retry_at
        event.locked_until = retry_at
        event.last_error = str(exc)
        event.attempts += 1

    @retry_on_exception(
        attempts=3,
        base_delay=1.0,
        backoff_factor=2.0,
        on_retry=_schedule_retry,
        retry_exceptions=(RedisError,),
    )
    async def _publish() -> None:
        payload = {**event.payload, "event_id": str(event.event_id)}
        event.payload = payload
        async with publisher:
            await publisher.publish(payload)
        event.published_at = datetime.now(timezone.utc)

    try:
        await _publish()
    except Exception as exc:
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=20)
        event.next_attempt_at = retry_at
        event.locked_until = retry_at
        event.last_error = str(exc)
        event.attempts += 1

        logger.error("Failed to publish outbox event %s", event.id)


async def outbox_publisher(publisher: OnboardingEventPublisher):
    """Находит неопубликованные события в таблице outbox_events и публикует их в очередь."""

    async with new_session() as session:
        result = await session.execute(
            select(OutboxEvent)
            .where(OutboxEvent.published_at.is_(None))
            .where(
                OutboxEvent.locked_until.is_(None)
                | (OutboxEvent.locked_until < datetime.now(timezone.utc))
            )
            .where(OutboxEvent.next_attempt_at <= datetime.now(timezone.utc))
            .limit(100)  
        )

        events = result.scalars().all()

        tasks = [publish_outbox_event(publisher, event) for event in events]
        await asyncio.gather(*tasks)

        await session.commit()


async def start_outbox_publisher(publisher: OnboardingEventPublisher, interval: int = 5):
    """Запускает периодическую публикацию событий из таблицы outbox_events в очередь."""

    while True:
        try:
            await outbox_publisher(publisher)
        except Exception as exc:
            logger.exception("Error in outbox publisher: %s", exc)
        await asyncio.sleep(interval)