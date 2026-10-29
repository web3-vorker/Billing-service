"""Инициализация onboarding-бота."""

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.redis import RedisStorage
from redis.asyncio import Redis

from bot.config.config import bot_config
from bot.handlers.onboarding_handlers import router
from bot.resilient_storage import ResilientFSMStorage


def init_bot(redis: Redis | None = None) -> tuple[Bot, Dispatcher]:
    if not bot_config.telegram_bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not configured")
    if not bot_config.billing_service_key:
        raise RuntimeError("BILLING_SERVICE_KEY is not configured")

    bot = Bot(
        token=bot_config.telegram_bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    redis_client = redis or Redis.from_url(
        bot_config.redis_url,
        decode_responses=True,
    )
    storage = ResilientFSMStorage(
        RedisStorage(
            redis=redis_client,
            state_ttl=bot_config.fsm_state_ttl,
            data_ttl=bot_config.fsm_data_ttl,
        )
    )
    dispatcher = Dispatcher(storage=storage)
    dispatcher.include_router(router)
    return bot, dispatcher
