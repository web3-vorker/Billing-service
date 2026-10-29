import logging
from collections.abc import Mapping
from typing import Any

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from redis.exceptions import RedisError


logger = logging.getLogger(__name__)


class ResilientFSMStorage(BaseStorage):
    def __init__(
        self,
        primary: BaseStorage,
        fallback: BaseStorage | None = None,
    ) -> None:
        self.primary = primary
        self.fallback = fallback or MemoryStorage()
        self._using_fallback = False

    async def _use_fallback(
        self,
        operation: str,
        exc: RedisError | TimeoutError,
    ) -> None:
        if not self._using_fallback:
            logger.warning(
                "Redis FSM storage unavailable during %s; using in-memory storage "
                "until the bot restarts: %s",
                operation,
                exc,
            )
            self._using_fallback = True

    async def set_state(
        self,
        key: StorageKey,
        state: str | State | None = None,
    ) -> None:
        if self._using_fallback:
            await self.fallback.set_state(key, state)
            return
        try:
            await self.primary.set_state(key, state)
        except (RedisError, TimeoutError) as exc:
            await self._use_fallback("set_state", exc)
            await self.fallback.set_state(key, state)

    async def get_state(self, key: StorageKey) -> str | None:
        if self._using_fallback:
            return await self.fallback.get_state(key)
        try:
            return await self.primary.get_state(key)
        except (RedisError, TimeoutError) as exc:
            await self._use_fallback("get_state", exc)
            return await self.fallback.get_state(key)

    async def set_data(
        self,
        key: StorageKey,
        data: Mapping[str, Any],
    ) -> None:
        if self._using_fallback:
            await self.fallback.set_data(key, data)
            return
        try:
            await self.primary.set_data(key, data)
        except (RedisError, TimeoutError) as exc:
            await self._use_fallback("set_data", exc)
            await self.fallback.set_data(key, data)

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        if self._using_fallback:
            return await self.fallback.get_data(key)
        try:
            return await self.primary.get_data(key)
        except (RedisError, TimeoutError) as exc:
            await self._use_fallback("get_data", exc)
            return await self.fallback.get_data(key)

    async def close(self) -> None:
        try:
            await self.primary.close()
        except RedisError:
            logger.warning("Could not close Redis FSM storage cleanly", exc_info=True)
        await self.fallback.close()
