from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Request

from app.redis.rate_limiter import RateLimiter, rate_limiter


def make_request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [],
            "client": ("127.0.0.1", 1234),
            "server": ("test", 80),
            "scheme": "http",
            "query_string": b"",
        }
    )


@pytest.mark.asyncio
async def test_rate_limiter_uses_atomic_redis_script(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = AsyncMock()
    redis.eval.return_value = 0
    monkeypatch.setattr("app.redis.rate_limiter.time", lambda: 100)
    limiter = RateLimiter(redis, max_requests=5, time_window=60)

    limited = await limiter.is_limited("123", "create_session")

    assert limited is False
    args = redis.eval.await_args.args
    assert args[1:6] == (
        1,
        "rate_limit:create_session:123",
        100_000,
        40_000,
        60_000,
    )
    assert args[6] == 5
    assert args[7]


@pytest.mark.asyncio
async def test_rate_limiter_returns_429_at_limit() -> None:
    redis = AsyncMock()
    redis.eval.return_value = 1
    dependency = rate_limiter(5, 60, "create_session")

    with pytest.raises(HTTPException) as exc_info:
        await dependency(make_request(), tg_id=123, redis=redis)

    assert exc_info.value.status_code == 429


@pytest.mark.asyncio
async def test_rate_limiter_fails_open_when_redis_is_unavailable() -> None:
    redis = AsyncMock()
    redis.eval.side_effect = ConnectionError("Redis unavailable")
    dependency = rate_limiter(5, 60, "create_session")

    await dependency(make_request(), tg_id=123, redis=redis)
