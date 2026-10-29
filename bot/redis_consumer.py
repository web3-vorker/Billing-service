"""Redis Streams consumer для уведомлений об оплате."""

import asyncio
import logging
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError

from app.db.session import new_session
from app.repositories.onboarding import OnboardingRepository
from app.repositories.payment import PaymentRepository
from bot.activation_messages import activation_failure_message
from bot.keyboards.onboarding_keyboards import (
    get_cancelled_payment_keyboard,
    get_support_keyboard,
)


logger = logging.getLogger(__name__)


class InvalidPaymentEvent(ValueError):
    pass


class PaymentEventDispatcher:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot
        self._handlers = {
            "onboarding.completed": self._payment_succeeded,
            "subscription.renewed": self._payment_succeeded,
            "onboarding.canceled": self._payment_canceled,
            "payment.succeeded": self._payment_succeeded,
            "payment.canceled": self._payment_canceled,
            "onboarding.activation_failed": self._activation_failed,
        }

    async def dispatch(self, fields: Mapping[str, Any]) -> None:
        event = fields.get("event")
        if not isinstance(event, str):
            raise InvalidPaymentEvent("Payment event type is missing or invalid")
        handler = self._handlers.get(event)
        if handler is None:
            logger.warning("Ignoring unsupported payment stream event: %r", event)
            return

        try:
            owner_tg_id = int(fields["owner_tg_id"])
            if owner_tg_id <= 0:
                raise ValueError
        except (KeyError, TypeError, ValueError) as exc:
            raise InvalidPaymentEvent("Payment event has missing or invalid fields") from exc

        if event in {
            "payment.canceled",
            "onboarding.canceled",
            "onboarding.activation_failed",
        }:
            onboarding_id = fields.get("onboarding_id")
            if not isinstance(onboarding_id, str) or not onboarding_id.strip():
                raise InvalidPaymentEvent("Onboarding event has no onboarding ID")
            if event == "onboarding.activation_failed":
                error_code = fields.get("error_code")
                if not isinstance(error_code, str) or not error_code:
                    raise InvalidPaymentEvent(
                        "Activation failure event has no error code"
                    )
                try:
                    session_id = UUID(onboarding_id)
                except ValueError as exc:
                    raise InvalidPaymentEvent(
                        "Activation failure event has an invalid onboarding ID"
                    ) from exc
                await handler(owner_tg_id, session_id, error_code)
            else:
                await handler(owner_tg_id, onboarding_id)
            return

        if event in {
            "payment.succeeded",
            "onboarding.completed",
            "subscription.renewed",
        }:
            default_type = "renewal" if event == "subscription.renewed" else "initial"
            payment_type = fields.get("type", default_type)
            if payment_type not in {"initial", "renewal"}:
                raise InvalidPaymentEvent(
                    f"Payment event has unsupported type: {payment_type!r}"
                )
            await handler(owner_tg_id, payment_type)
            return

        await handler(owner_tg_id)

    async def _payment_succeeded(
        self,
        owner_tg_id: int,
        payment_type: str = "initial",
    ) -> None:
        if payment_type == "renewal":
            await self.bot.send_message(
                owner_tg_id,
                "✅ <b>Подписка продлена!</b>\n\n"
                "Оплата прошла успешно, доступ к сервису продлён.",
            )
            return

        await self.bot.send_message(
            owner_tg_id,
            "🎉 <b>Оплата прошла успешно!</b>\n\n"
            "Подключение вашего бизнеса завершено, сервис готов к работе.",
        )

    async def _payment_canceled(
        self,
        owner_tg_id: int,
        onboarding_id: str,
    ) -> None:
        await self.bot.send_message(
            owner_tg_id,
            "🚫 <b>Платёж отменён.</b>\n\nВы можете начать оплату повторно.",
            reply_markup=get_cancelled_payment_keyboard(onboarding_id),
        )

    async def _activation_failed(
        self,
        owner_tg_id: int,
        onboarding_id: UUID,
        error_code: str,
    ) -> None:
        async with new_session() as db_session:
            onboarding = await OnboardingRepository(db_session).get_by_id(onboarding_id)
            if onboarding is not None:
                owner_tg_id = onboarding.owner_tg_id
                session_id = onboarding.id
                bot_id = onboarding.bot_id
                business_id = onboarding.business_id
                payment = await PaymentRepository(db_session).get_by_onboarding_id(
                    onboarding_id
                )
            else:
                payment = None

        if onboarding is None:
            logger.error(
                "Onboarding session %s not found for activation failure event",
                onboarding_id,
            )
            await self.bot.send_message(
                owner_tg_id,
                "⚠️ <b>Оплата прошла, но подключение не завершено</b>\n\n"
                "Платёж уже подтверждён и повторно запрашиваться не будет. "
                "Если повторные попытки не помогут, обязательно обратитесь "
                "в поддержку.",
                reply_markup=get_support_keyboard(
                    (
                        "Здравствуйте! Оплата прошла, но подключение не "
                        "завершилось.\n\n"
                        f"Onboarding session ID: {onboarding_id}\n"
                        f"Telegram ID: {owner_tg_id}"
                    ),
                    str(onboarding_id),
                ),
            )
            return

        payment_id = (
            payment.provider_payment_id
            if payment is not None and payment.provider_payment_id
            else payment.id
            if payment is not None
            else "не найден"
        )
        support_message = (
            "Здравствуйте! Оплата прошла, но подключение не удалось "
            "завершить. Помогите, пожалуйста.\n\n"
            "Мои данные:\n"
            f"Onboarding session ID: {session_id}\n"
            f"Payment ID: {payment_id}\n"
            f"Telegram ID: {owner_tg_id}\n"
            f"Telegram Bot ID: {bot_id}\n"
            f"Business ID: {business_id}"
        )

        await self.bot.send_message(
            owner_tg_id,
            activation_failure_message(error_code),
            reply_markup=get_support_keyboard(
                support_message,
                str(onboarding_id),
            ),
        )


class PaymentEventConsumer:
    processed_event_ids_key = "billing:processed_outbox_event_ids"

    def __init__(
        self,
        *,
        redis: Redis,
        bot: Bot,
        stream: str = "payment_events",
        group: str = "onboarding-telegram-bot",
        consumer: str = "onboarding-bot",
        claim_idle_ms: int = 60_000,
        block_ms: int = 5_000,
    ) -> None:
        self.redis = redis
        self.stream = stream
        self.group = group
        self.consumer = consumer
        self.claim_idle_ms = claim_idle_ms
        self.block_ms = block_ms
        self.dispatcher = PaymentEventDispatcher(bot)
        self._redis_unavailable_logged = False

    def _log_redis_unavailable(self, exc: RedisError) -> None:
        if not self._redis_unavailable_logged:
            logger.warning("Redis unavailable for payment events; retrying: %s", exc)
            self._redis_unavailable_logged = True

    def _log_redis_restored(self) -> None:
        if self._redis_unavailable_logged:
            logger.info("Redis connection restored for payment events")
            self._redis_unavailable_logged = False

    async def _ensure_group(self) -> None:
        try:
            await self.redis.xgroup_create(
                self.stream,
                self.group,
                id="$",
                mkstream=True,
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def _process(self, message_id: str, fields: Mapping[str, Any]) -> None:
        event_id = fields.get("event_id")
        if event_id is not None and (
            not isinstance(event_id, str) or not event_id.strip()
        ):
            logger.error(
                "Discarding event %s from stream %s with an invalid event_id",
                message_id,
                self.stream,
            )
            await self.redis.xack(self.stream, self.group, message_id)
            return

        if event_id is not None:
            try:
                if await self.redis.sismember(
                    self.processed_event_ids_key,
                    event_id,
                ):
                    logger.info(
                        "Skipping already processed outbox event %s",
                        event_id,
                    )
                    await self.redis.xack(self.stream, self.group, message_id)
                    return
            except RedisError as exc:
                self._log_redis_unavailable(exc)
                return

        try:
            await self.dispatcher.dispatch(fields)
        except InvalidPaymentEvent as exc:
            logger.error(
                "Discarding malformed event %s from stream %s: %s",
                message_id,
                self.stream,
                exc,
            )
        except TelegramAPIError:
            logger.exception(
                "Telegram delivery failed for payment event %s; it remains pending",
                message_id,
            )
            return
        except Exception:
            logger.exception(
                "Failed to process payment event %s; it remains pending",
                message_id,
            )
            return

        if event_id is not None:
            try:
                await self.redis.sadd(self.processed_event_ids_key, event_id)
            except RedisError as exc:
                self._log_redis_unavailable(exc)
                return

        await self.redis.xack(self.stream, self.group, message_id)

    async def _claim_pending(self) -> None:
        cursor = "0-0"
        while True:
            cursor, messages, _ = await self.redis.xautoclaim(
                self.stream,
                self.group,
                self.consumer,
                min_idle_time=self.claim_idle_ms,
                start_id=cursor,
                count=10,
            )
            for message_id, fields in messages:
                await self._process(message_id, fields)
            if cursor == "0-0":
                break

    async def run(self) -> None:
        while True:
            try:
                await self._ensure_group()
                await self._claim_pending()
                batches = await self.redis.xreadgroup(
                    self.group,
                    self.consumer,
                    {self.stream: ">"},
                    count=10,
                    block=self.block_ms,
                )
                self._log_redis_restored()
                for _, messages in batches:
                    for message_id, fields in messages:
                        await self._process(message_id, fields)
            except asyncio.CancelledError:
                raise
            except RedisError as exc:
                self._log_redis_unavailable(exc)
                await asyncio.sleep(1)
