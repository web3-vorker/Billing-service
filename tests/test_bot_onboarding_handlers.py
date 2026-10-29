from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from bot.handlers import onboarding_handlers as handlers
from bot.states.onboarding_states import OnboardingStates
from bot.utils.onboarding_api import OnboardingAPIError


class FakeState:
    def __init__(self, data=None) -> None:
        self.data = data or {}
        self.state = None
        self.clear = AsyncMock()
        self.set_state = AsyncMock(side_effect=self._set_state)
        self.update_data = AsyncMock(side_effect=self._update_data)

    async def _set_state(self, state):
        self.state = state

    async def _update_data(self, **kwargs):
        self.data.update(kwargs)

    async def get_data(self):
        return self.data.copy()


class FakeMessage:
    def __init__(self, text=None, *, user_id=123, bot=None) -> None:
        self.text = text
        self.from_user = SimpleNamespace(
            id=user_id,
            username="owner",
            first_name="Alex",
            last_name=None,
        )
        self.bot = bot
        self.answer = AsyncMock()
        self.delete = AsyncMock()
        self.edit_text = AsyncMock()
        self.edit_reply_markup = AsyncMock()


class FakeCallback:
    def __init__(self, data, *, user_id=123, message=None) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = message
        self.answer = AsyncMock()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [None, "", " " * 2, "x" * 101])
async def test_business_name_rejects_empty_or_overlong_values(name) -> None:
    message = FakeMessage(name)
    state = FakeState()

    await handlers.process_business_name(message, state)

    message.answer.assert_awaited_once()
    state.update_data.assert_not_awaited()
    state.set_state.assert_not_awaited()


@pytest.mark.asyncio
async def test_business_name_trims_input_and_advances_state() -> None:
    message = FakeMessage("  Studio  ")
    state = FakeState()

    await handlers.process_business_name(message, state)

    message.delete.assert_awaited_once()
    assert state.data["business_name"] == "Studio"
    assert state.state == OnboardingStates.selecting_working_hours_start_hour


@pytest.mark.asyncio
async def test_submitted_bot_identity_is_read_from_telegram_get_me(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeSubmittedBot:
        def __init__(self) -> None:
            self.get_me = AsyncMock(return_value=SimpleNamespace(id=456))
            self.entered = False
            self.closed = False

        async def __aenter__(self):
            self.entered = True
            return self

        async def __aexit__(self, *_args):
            self.closed = True

    submitted_bot = FakeSubmittedBot()

    def bot_factory(*, token):
        assert token == "telegram-test-token"
        return submitted_bot

    monkeypatch.setattr(handlers, "Bot", bot_factory)

    bot_tg_id = await handlers._get_submitted_bot_tg_id("telegram-test-token")

    assert bot_tg_id == 456
    submitted_bot.get_me.assert_awaited_once()
    assert submitted_bot.entered
    assert submitted_bot.closed


@pytest.mark.asyncio
async def test_working_hours_reject_invalid_start_and_end_before_start() -> None:
    bad_start = FakeMessage("9am")
    state = FakeState()
    await handlers.process_working_hours_start(bad_start, state)
    bad_start.answer.assert_awaited_once()
    state.set_state.assert_not_awaited()

    state = FakeState({"working_hours_start": "09:00"})
    bad_end = FakeMessage("08:59")
    await handlers.process_working_hours_end(bad_end, state)
    bad_end.answer.assert_awaited_once()
    assert state.state is None


@pytest.mark.asyncio
async def test_working_hours_end_initializes_weekend_selection() -> None:
    message = FakeMessage("18:00")
    state = FakeState({"working_hours_start": "09:00"})

    await handlers.process_working_hours_end(message, state)

    assert state.data["working_hours_end"] == "18:00"
    assert state.data["weekend_days"] == []
    assert state.state == OnboardingStates.selecting_weekend_days


@pytest.mark.asyncio
async def test_weekend_toggle_and_finish_update_state_and_keyboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callback_message = SimpleNamespace(
        edit_reply_markup=AsyncMock(),
        edit_text=AsyncMock(),
    )
    state = FakeState({"weekend_days": [5]})
    toggle = FakeCallback("onboarding:weekend:toggle:6", message=callback_message)
    plan_id = uuid4()
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_plans",
        AsyncMock(
            return_value={
                "plans": [
                    {
                        "id": str(plan_id),
                        "code": "pro",
                        "name": "Pro",
                        "price": "1499.00",
                        "currency": "RUB",
                    }
                ]
            }
        ),
    )

    await handlers.toggle_weekend_day(toggle, state)

    assert state.data["weekend_days"] == [5, 6]
    assert callback_message.edit_reply_markup.await_count == 1

    finish = FakeCallback("onboarding:weekend:done", message=callback_message)
    await handlers.finish_weekend_days(finish, state)

    assert state.state == OnboardingStates.selecting_plan
    callback_message.edit_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_plan_rejects_unknown_choice_and_accepts_valid_choice() -> None:
    plan_id = uuid4()
    invalid = FakeCallback(f"onboarding:plan:{uuid4()}")
    state = FakeState()
    await handlers.process_plan(invalid, state)
    invalid.answer.assert_awaited_once_with("Неизвестный тариф.", show_alert=True)
    state.update_data.assert_not_awaited()

    callback_message = SimpleNamespace(edit_text=AsyncMock())
    valid = FakeCallback(f"onboarding:plan:{plan_id}", message=callback_message)
    state = FakeState(
        {
            "business_name": "Studio",
            "working_hours_start": "09:00",
            "working_hours_end": "18:00",
            "weekend_days": [5, 6],
            "available_plans": [
                {
                    "id": str(plan_id),
                    "code": "pro",
                    "name": "Pro",
                    "price": "1499.00",
                    "currency": "RUB",
                }
            ],
        }
    )
    await handlers.process_plan(valid, state)

    assert state.data["plan"] == "pro"
    assert state.data["plan_name"] == "Pro"
    assert state.data["plan_price"] == "1499.00"
    assert state.state == OnboardingStates.confirming_business
    assert "Суббота" in callback_message.edit_text.await_args.args[0]


@pytest.mark.asyncio
async def test_bot_token_creates_session_provisions_and_requests_payment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    message = FakeMessage("telegram-test-token")
    state = FakeState(
        {
            "business_name": "Studio",
            "working_hours_start": "09:00",
            "working_hours_end": "18:00",
            "weekend_days": [5, 6],
            "plan": "Pro",
        }
    )
    create_session = AsyncMock(return_value={"id": str(onboarding_id)})
    provision_business = AsyncMock(return_value={"success": True})
    request_payment = AsyncMock()
    monkeypatch.setattr(handlers.onboarding_api, "create_session", create_session)
    get_submitted_bot_tg_id = AsyncMock(return_value=456)
    monkeypatch.setattr(
        handlers,
        "_get_submitted_bot_tg_id",
        get_submitted_bot_tg_id,
    )
    monkeypatch.setattr(
        handlers.onboarding_api, "provision_business", provision_business
    )
    monkeypatch.setattr(handlers, "_request_payment", request_payment)

    await handlers.process_bot_token(message, state)

    message.delete.assert_awaited_once()
    get_submitted_bot_tg_id.assert_awaited_once_with("telegram-test-token")
    create_session.assert_awaited_once_with(
        owner_tg_id=123,
        business_name="Studio",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[5, 6],
        plan="Pro",
        username="owner",
        first_name="Alex",
        last_name=None,
    )
    provision_business.assert_awaited_once_with(
        onboarding_id,
        "telegram-test-token",
        owner_tg_id=123,
        bot_tg_id=456,
    )
    request_payment.assert_awaited_once_with(
        message,
        state,
        onboarding_id,
        owner_tg_id=123,
    )
    assert "telegram-test-token" not in state.data.values()


@pytest.mark.asyncio
async def test_registered_bot_error_prompts_for_another_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = FakeMessage("telegram-test-token")
    state = FakeState(
        {
            "onboarding_id": str(uuid4()),
            "business_name": "Studio",
            "working_hours_start": "09:00",
            "working_hours_end": "18:00",
            "weekend_days": [],
            "plan": "Pro",
        }
    )
    monkeypatch.setattr(
        handlers,
        "_get_submitted_bot_tg_id",
        AsyncMock(return_value=456),
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "provision_business",
        AsyncMock(
            side_effect=OnboardingAPIError(
                "already registered",
                status=409,
                error_code="bot_already_registered",
            )
        ),
    )

    await handlers.process_bot_token(message, state)

    assert "уже зарегистрирован" in message.answer.await_args.args[0]
    assert state.state == OnboardingStates.entering_bot_token


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_code", "expected_message"),
    [
        ("invalid_bot_token", "не прошёл проверку Telegram"),
        ("bot_already_registered", "уже зарегистрирован"),
        ("gateway_service_error", "временно недоступен"),
        ("business_activation_failed", "Оплата прошла"),
    ],
)
async def test_bot_token_failure_shows_specific_message(
    error_code: str,
    expected_message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = FakeMessage("telegram-test-token")
    state = FakeState(
        {
            "onboarding_id": str(uuid4()),
            "business_name": "Studio",
            "working_hours_start": "09:00",
            "working_hours_end": "18:00",
            "weekend_days": [],
            "plan": "Pro",
        }
    )
    monkeypatch.setattr(
        handlers,
        "_get_submitted_bot_tg_id",
        AsyncMock(return_value=456),
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "provision_business",
        AsyncMock(
            side_effect=OnboardingAPIError(
                "technical backend message",
                status=502,
                error_code=error_code,
            )
        ),
    )

    await handlers.process_bot_token(message, state)

    response_text = message.answer.await_args.args[0]
    assert expected_message in response_text
    assert "technical backend message" not in response_text


@pytest.mark.asyncio
async def test_payment_request_distinguishes_activation_failure_from_payment_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    message = FakeMessage(
        bot=SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="onboarding_bot"))
        )
    )
    state = FakeState()
    monkeypatch.setattr(
        handlers.onboarding_api,
        "create_payment",
        AsyncMock(
            side_effect=OnboardingAPIError(
                "technical error",
                status=502,
                error_code="bot_activation_failed",
            )
        ),
    )

    await handlers._request_payment(message, state, onboarding_id, 123)

    response_text = message.answer.await_args.args[0]
    assert "Оплата прошла" in response_text
    assert "Платёж подтверждён" in response_text
    assert message.answer.await_args.kwargs["reply_markup"]
    callback_data = message.answer.await_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
    assert callback_data.startswith("onboarding:retry-activation:")


@pytest.mark.asyncio
async def test_payment_request_handles_paid_status_and_clears_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    message = FakeMessage(bot=SimpleNamespace(get_me=AsyncMock(
        return_value=SimpleNamespace(username="onboarding_bot")
    )))
    state = FakeState()
    monkeypatch.setattr(
        handlers.onboarding_api,
        "create_payment",
        AsyncMock(return_value={"status": "paid"}),
    )
    await handlers._request_payment(message, state, onboarding_id, 123)

    state.clear.assert_awaited_once()
    assert "Оплата подтверждена" in message.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_payment_request_failure_keeps_retry_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    message = FakeMessage(
        bot=SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="onboarding_bot"))
        )
    )
    state = FakeState()
    monkeypatch.setattr(
        handlers.onboarding_api,
        "create_payment",
        AsyncMock(side_effect=OnboardingAPIError("unavailable")),
    )

    await handlers._request_payment(message, state, onboarding_id, 123)

    assert state.state == OnboardingStates.waiting_for_payment
    assert state.data["onboarding_id"] == str(onboarding_id)
    assert message.answer.await_args.kwargs["reply_markup"]


@pytest.mark.asyncio
async def test_retry_activation_calls_retry_endpoint_and_reports_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    message = FakeMessage()
    callback = FakeCallback(
        f"onboarding:retry-activation:{onboarding_id}",
        message=message,
    )
    callback.bot = SimpleNamespace(
        get_me=AsyncMock(return_value=SimpleNamespace(username="onboarding_bot"))
    )
    get_session = AsyncMock(
        return_value={"owner_tg_id": callback.from_user.id, "status": "FAILED"}
    )
    retry = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(handlers.onboarding_api, "get_session", get_session)
    monkeypatch.setattr(handlers.onboarding_api, "retry", retry)

    await handlers.retry_activation(callback)

    retry.assert_awaited_once_with(
        onboarding_id,
        "https://t.me/onboarding_bot",
        owner_tg_id=callback.from_user.id,
    )
    message.edit_text.assert_awaited_once_with(
        "🎉 <b>Подключение завершено.</b>\n\n"
        "Бизнес активирован, Telegram-бот запущен.",
        reply_markup=None,
    )
    callback.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_retry_activation_failure_returns_reason_and_retry_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    message = FakeMessage()
    callback = FakeCallback(
        f"onboarding:retry-activation:{onboarding_id}",
        message=message,
    )
    callback.bot = SimpleNamespace(
        get_me=AsyncMock(return_value=SimpleNamespace(username="onboarding_bot"))
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_session",
        AsyncMock(return_value={"owner_tg_id": callback.from_user.id}),
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "retry",
        AsyncMock(
            side_effect=OnboardingAPIError(
                "gateway unavailable",
                status=502,
                error_code="bot_activation_failed",
            )
        ),
    )
    await handlers.retry_activation(callback)

    assert "Telegram Gateway" in message.edit_text.await_args.args[0]
    assert message.edit_text.await_args.kwargs["reply_markup"]
    assert callback.answer.awaited
