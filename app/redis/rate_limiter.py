from redis.asyncio import Redis
from fastapi import Depends, HTTPException, Header, Request
from time import time
from uuid import uuid4

from app.redis.connection import get_redis_client
from app.utils.logger import logger


class RateLimiter:
    _CHECK_AND_ADD_SCRIPT = """
        local key = KEYS[1]
        local now = tonumber(ARGV[1])
        local window_start = tonumber(ARGV[2])
        local window_ms = tonumber(ARGV[3])
        local max_requests = tonumber(ARGV[4])

        redis.call('ZREMRANGEBYSCORE', key, '-inf', window_start)
        local count = redis.call('ZCARD', key)

        if count >= max_requests then
            return 1
        end

        redis.call('ZADD', key, now, ARGV[5])
        redis.call('PEXPIRE', key, window_ms)
        return 0
    """

    def __init__(self, redis: Redis, max_requests: int, time_window: int):
        self._redis = redis
        self.max_requests = max_requests
        self.time_window = time_window


    async def is_limited(self, identifier: str, endpoint: str) -> bool:
        key = f"rate_limit:{endpoint}:{identifier}"
        now = int(time() * 1000)
        window_start = now - self.time_window * 1000

        return bool(
            await self._redis.eval(
                self._CHECK_AND_ADD_SCRIPT,
                1,
                key,
                now,
                window_start,
                self.time_window * 1000,
                self.max_requests,
                uuid4().hex,
            )
        )


def rate_limiter(max_requests: int, time_window: int, endpoint: str):
    async def dependency(
        request: Request,
        tg_id: int | None = Header(None, alias="X-TG-ID"),
        redis: Redis = Depends(get_redis_client)
    ):
        try:
            identifier = (
                str(tg_id)
                if tg_id is not None
                else request.client.host if request.client else "unknown"
            )
            limiter = RateLimiter(redis, max_requests, time_window)

            if await limiter.is_limited(identifier, endpoint):
                raise HTTPException(status_code=429, detail="Too many requests")
        except HTTPException:
            raise
        except Exception:
            logger.error("Rate limiter error for %s", endpoint)

    return dependency