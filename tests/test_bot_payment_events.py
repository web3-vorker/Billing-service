from contextlib import asynccontextmanager
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest

from bot import redis_consumer
from bot.redis_consumer import PaymentEventConsumer


class FakeRedis:
    def __init__(self) -> None:
        self.acknowledged: list[str] = []
        self.pending: tuple[str, dict[str, str]] | None = None
        self.processed_event_ids: set[str] = set()

    async def sismember(self, _key: str, event_id: str) -> bool:
        return event_id in self.processed_event_ids

    async def sadd(self, _key: str, event_id: str) -> int:
        previous_size = len(self.processed_event_ids)
        self.processed_event_ids.add(event_id)
        return int(len(self.processed_event_ids) > previous_size)

    async def xack(self, _stream: str, _group: str, message_id: str) -> None:
        assert _stream == "payment_events"
        assert _group == "onboarding-telegram-bot"
        self.acknowledged.append(message_id)

    async def xautoclaim(
        self,
        _stream: str,
        _group: str,
        _consumer: str,
        *,
        min_idle_time: int,
        start_id: str,
        count: int,
    ) -> tuple[str, list[tuple[str, dict[str, str]]], list[str]]:
        assert min_idle_time == 60_000
        assert start_id == "0-0"
        assert count == 10
        messages = [self.pending] if self.pending is not None else []
        self.pending = None
        return "0-0", messages, []


class FakeBot:
    def __init__(self, *, fail_send: bool = False) -> None:
        self.fail_send = fail_send
        self.sent: list[tuple[int, str]] = []
        self.options: list[dict[str, object]] = []

    async def send_message(
        self,
        chat_id: int,
        text: str,
        **_kwargs: object,
    ) -> None:
        if self.fail_send:
            raise RuntimeError("simulated Telegram delivery failure")
        self.sent.append((chat_id, text))
        self.options.append(_kwargs)


@pytest.mark.asyncio
async def test_payment_event_is_acked_after_successful_delivery() -> None:
    redis = FakeRedis()
    bot = FakeBot()
    consumer = PaymentEventConsumer(redis=redis, bot=bot)  # type: ignore[arg-type]

    await consumer._process(
        "1-0",
        {
            "event": "onboarding.completed",
            "owner_tg_id": "123",
            "onboarding_id": "session-1",
            "payment_id": "payment-1",
            "event_id": "event-1",
            "type": "initial",
        },
    )

    assert bot.sent and bot.sent[0][0] == 123
    assert redis.acknowledged == ["1-0"]
    assert redis.processed_event_ids == {"event-1"}


@pytest.mark.asyncio
async def test_duplicate_outbox_event_is_skipped_and_acked() -> None:
    redis = FakeRedis()
    bot = FakeBot()
    consumer = PaymentEventConsumer(redis=redis, bot=bot)  # type: ignore[arg-type]

    event = {
        "event": "onboarding.completed",
        "event_id": "event-1",
        "owner_tg_id": "123",
        "onboarding_id": "session-1",
        "payment_id": "payment-1",
        "type": "initial",
    }
    await consumer._process("1-2", event)
    await consumer._process("1-3", event)

    assert len(bot.sent) == 1
    assert redis.acknowledged == ["1-2", "1-3"]
    assert redis.processed_event_ids == {"event-1"}


@pytest.mark.asyncio
async def test_renewal_payment_event_notifies_user_that_subscription_was_extended() -> None:
    redis = FakeRedis()
    bot = FakeBot()
    consumer = PaymentEventConsumer(redis=redis, bot=bot)  # type: ignore[arg-type]

    await consumer._process(
        "1-1",
        {
            "event": "subscription.renewed",
            "type": "renewal",
            "owner_tg_id": "123",
            "payment_id": "payment-2",
        },
    )

    assert bot.sent == [
        (
            123,
            "✅ <b>Подписка продлена!</b>\n\n"
            "Оплата прошла успешно, доступ к сервису продлён.",
        )
    ]
    assert redis.acknowledged == ["1-1"]


@pytest.mark.asyncio
async def test_failed_telegram_delivery_leaves_event_pending() -> None:
    redis = FakeRedis()
    bot = FakeBot(fail_send=True)
    consumer = PaymentEventConsumer(redis=redis, bot=bot)  # type: ignore[arg-type]

    await consumer._process(
        "2-0",
        {
            "event": "onboarding.completed",
            "owner_tg_id": "123",
            "onboarding_id": "session-1",
            "payment_id": "payment-1",
            "event_id": "event-2",
            "type": "initial",
        },
    )

    assert redis.acknowledged == []
    assert redis.processed_event_ids == set()


@pytest.mark.asyncio
async def test_pending_event_is_retried_and_acked_after_telegram_recovers() -> None:
    redis = FakeRedis()
    event = {
        "event": "onboarding.completed",
        "event_id": "event-3",
        "owner_tg_id": "123",
        "onboarding_id": "session-1",
        "payment_id": "payment-1",
    }
    redis.pending = ("2-0", event)
    bot = FakeBot(fail_send=True)
    consumer = PaymentEventConsumer(redis=redis, bot=bot)  # type: ignore[arg-type]

    await consumer._process("2-0", event)
    assert redis.acknowledged == []

    bot.fail_send = False
    await consumer._claim_pending()

    assert bot.sent == [
        (
            123,
            "🎉 <b>Оплата прошла успешно!</b>\n\n"
            "Подключение вашего бизнеса завершено, сервис готов к работе.",
        )
    ]
    assert redis.acknowledged == ["2-0"]


@pytest.mark.asyncio
async def test_malformed_event_is_acknowledged_after_logging() -> None:
    redis = FakeRedis()
    consumer = PaymentEventConsumer(redis=redis, bot=FakeBot())  # type: ignore[arg-type]

    await consumer._process("3-0", {"event": "payment.succeeded"})

    assert redis.acknowledged == ["3-0"]


@pytest.mark.asyncio
async def test_canceled_payment_includes_retry_action() -> None:
    redis = FakeRedis()
    bot = FakeBot()
    consumer = PaymentEventConsumer(redis=redis, bot=bot)  # type: ignore[arg-type]

    await consumer._process(
        "4-0",
        {
            "event": "onboarding.canceled",
            "owner_tg_id": "123",
            "onboarding_id": "00000000-0000-0000-0000-000000000001",
            "payment_id": "payment-1",
        },
    )

    assert bot.sent and "Платёж отменён" in bot.sent[0][1]
    assert bot.options[0]["reply_markup"]
    assert redis.acknowledged == ["4-0"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_code", "expected_message"),
    [
        ("business_activation_failed", "Main Backend"),
        ("bot_activation_failed", "Telegram Gateway"),
    ],
)
async def test_activation_failure_notifies_user_with_retry_button(
    error_code: str,
    expected_message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = FakeRedis()
    bot = FakeBot()
    consumer = PaymentEventConsumer(redis=redis, bot=bot)  # type: ignore[arg-type]
    session_id = UUID("00000000-0000-0000-0000-000000000001")

    class FakeOnboardingRepository:
        def __init__(self, _session) -> None:
            pass

        async def get_by_id(self, requested_id: UUID) -> SimpleNamespace:
            assert requested_id == session_id
            return SimpleNamespace(
                owner_tg_id=123,
                id=session_id,
                bot_id=456,
                business_id=789,
            )

    class FakePaymentRepository:
        def __init__(self, _session) -> None:
            pass

        async def get_by_onboarding_id(self, requested_id: UUID) -> SimpleNamespace:
            assert requested_id == session_id
            return SimpleNamespace(
                id=UUID("00000000-0000-0000-0000-000000000002"),
                provider_payment_id="provider-payment-123",
            )

    @asynccontextmanager
    async def fake_session():
        yield object()

    monkeypatch.setattr(redis_consumer, "new_session", fake_session)
    monkeypatch.setattr(
        redis_consumer,
        "OnboardingRepository",
        FakeOnboardingRepository,
    )
    monkeypatch.setattr(
        redis_consumer,
        "PaymentRepository",
        FakePaymentRepository,
    )
    monkeypatch.setattr(
        "bot.keyboards.onboarding_keyboards.bot_config",
        SimpleNamespace(support_url="https://t.me/support_account"),
    )

    await consumer._process(
        "5-0",
        {
            "event": "onboarding.activation_failed",
            "owner_tg_id": "123",
            "onboarding_id": "00000000-0000-0000-0000-000000000001",
            "error_code": error_code,
        },
    )

    assert bot.sent and expected_message in bot.sent[0][1]
    assert "повторно запрашиваться не будет" in bot.sent[0][1]
    assert (
        "Если при повторных попытках не удалось закончить регистрацию"
        in bot.sent[0][1]
    )
    assert bot.options[0]["reply_markup"]
    keyboard = bot.options[0]["reply_markup"]
    assert keyboard.inline_keyboard[0][0].callback_data.startswith(
        "onboarding:retry-activation:"
    )
    support_url = urlsplit(keyboard.inline_keyboard[1][0].url)
    support_message = parse_qs(support_url.query)["text"][0]
    assert f"Onboarding session ID: {session_id}" in support_message
    assert "Payment ID: provider-payment-123" in support_message
    assert "Telegram ID: 123" in support_message
    assert "Telegram Bot ID: 456" in support_message
    assert "Business ID: 789" in support_message
    assert redis.acknowledged == ["5-0"]
