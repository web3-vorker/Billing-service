import asyncio
from collections.abc import Mapping
from redis.asyncio import Redis

from app.redis.connection import create_redis_client


class OnboardingEventPublisher:
    def __init__(self, redis: Redis | None = None):
        self.redis = redis
        self._provided_redis = redis is not None
        self._context_lock = asyncio.Lock()

    async def __aenter__(self):
        await self._context_lock.acquire()
        try:
            if not self._provided_redis:
                self.redis = create_redis_client()
        except BaseException:
            self._context_lock.release()
            raise
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        try:
            if not self._provided_redis and self.redis:
                await self.redis.aclose()
        finally:
            if not self._provided_redis:
                self.redis = None
            self._context_lock.release()

    async def publish(self, payload: Mapping[str, str]) -> None:
        """Публикует событие в очередь Redis."""
        if not self.redis:
            async with self:
                await self.redis.xadd("payment_events", dict(payload))
            return

        await self.redis.xadd("payment_events", dict(payload))
