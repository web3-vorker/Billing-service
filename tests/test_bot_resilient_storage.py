from unittest.mock import AsyncMock

import pytest
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from redis.exceptions import ConnectionError as RedisConnectionError

from bot.resilient_storage import ResilientFSMStorage


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "redis_error",
    [
        RedisConnectionError("Redis unavailable"),
        TimeoutError("Redis operation timed out"),
    ],
)
async def test_fsm_storage_falls_back_to_memory_when_redis_is_unavailable(
    caplog: pytest.LogCaptureFixture,
    redis_error: Exception,
) -> None:
    redis_storage = MemoryStorage()
    redis_storage.get_state = AsyncMock(side_effect=redis_error)
    storage = ResilientFSMStorage(redis_storage)
    key = StorageKey(
        bot_id=1,
        chat_id=123,
        user_id=123,
    )

    assert await storage.get_state(key) is None
    await storage.set_state(key, "awaiting_business_name")

    assert await storage.get_state(key) == "awaiting_business_name"
    assert "using in-memory storage until the bot restarts" in caplog.text
    redis_storage.get_state.assert_awaited_once_with(key)

    await storage.close()
