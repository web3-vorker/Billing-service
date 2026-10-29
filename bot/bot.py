"""Точка входа для Telegram onboarding-бота."""

import asyncio
import logging

from redis.asyncio import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from bot.config.config import bot_config
from bot.init_bot import init_bot
from bot.redis_consumer import PaymentEventConsumer


logging.basicConfig(
    level=getattr(logging, bot_config.log_level, logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)


async def main() -> None:
    redis = Redis.from_url(
        bot_config.redis_url,
        decode_responses=True,
        socket_connect_timeout=1,
        socket_timeout=1,
        retry=Retry(NoBackoff(), retries=0),
    )
    bot, dispatcher = init_bot(redis)
    consumer = PaymentEventConsumer(
        redis=redis,
        bot=bot,
        stream=bot_config.redis_stream,
        group=bot_config.redis_consumer_group,
        consumer=bot_config.redis_consumer_name,
        claim_idle_ms=bot_config.redis_claim_idle_ms,
        block_ms=bot_config.redis_block_ms,
    )
    consumer_task = asyncio.create_task(consumer.run(), name="payment-event-consumer")

    try:
        logger.info("Starting Telegram onboarding bot")
        await dispatcher.start_polling(bot)
    finally:
        consumer_task.cancel()
        try:
            await consumer_task
        except asyncio.CancelledError:
            pass
        await dispatcher.storage.close()
        await bot.session.close()
        logger.info("Telegram onboarding bot stopped")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Telegram onboarding bot stopped by user")
