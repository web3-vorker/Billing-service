from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4
from urllib.parse import parse_qs, urlsplit

import pytest
from aiogram.enums import ButtonStyle

from bot.handlers import onboarding_handlers as handlers
from bot.keyboards.onboarding_keyboards import (
    get_cancel_session_confirmation_keyboard,
    get_payment_keyboard,
    get_main_menu_keyboard,
    get_plan_keyboard,
    get_support_keyboard,
)
from bot.states.onboarding_states import OnboardingStates


class FakeState:
    def __init__(self, data=None, current_state=None) -> None:
        self.data = data or {}
        self.current_state = current_state

    async def get_state(self):
        return self.current_state

    async def get_data(self):
        return self.data.copy()

    async def set_state(self, state):
        self.current_state = state.state

    async def update_data(self, **kwargs):
        self.data.update(kwargs)

    async def clear(self):
        self.data.clear()
        self.current_state = None


class FakeCallback:
    def __init__(self, data, message=None) -> None:
        self.data = data
        self.message = message or SimpleNamespace(
            edit_text=AsyncMock(),
            edit_reply_markup=AsyncMock(),
            answer=AsyncMock(),
        )
        self.answer = AsyncMock()


@pytest.mark.asyncio
async def test_time_picker_selects_start_and_filters_end_minutes() -> None:
    state = FakeState(
        {"business_name": "Studio"},
        OnboardingStates.selecting_working_hours_start_hour,
    )
    callback = FakeCallback("onboarding:time:hour:start:9")

    await handlers.select_working_hour(callback, state)

    assert state.current_state == OnboardingStates.selecting_working_hours_start_minute.state
    await handlers.select_working_minute(
        FakeCallback("onboarding:time:minute:start:9:30"),
        state,
    )
    assert state.data["working_hours_start"] == "09:30"
    assert state.current_state == OnboardingStates.selecting_working_hours_end_hour.state

    end_hour_callback = FakeCallback("onboarding:time:hour:end:9")
    await handlers.select_working_hour(end_hour_callback, state)
    minute_keyboard = end_hour_callback.message.edit_text.await_args.kwargs["reply_markup"]
    assert [
        button.callback_data
        for button in minute_keyboard.inline_keyboard[0]
    ] == ["onboarding:time:minute:end:9:45"]

    await handlers.select_working_minute(
        FakeCallback("onboarding:time:minute:end:9:45"),
        state,
    )
    assert state.data["working_hours_end"] == "09:45"
    assert state.current_state == OnboardingStates.selecting_weekend_days.state


def test_payment_keyboard_includes_configured_support_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "bot.keyboards.onboarding_keyboards.bot_config",
        SimpleNamespace(support_url="https://t.me/support_account"),
    )

    markup = get_payment_keyboard(
        "session-id",
        "https://yookassa.example/checkout",
        "provider-payment-id",
        123456,
    )

    support_button = markup.inline_keyboard[2][0]
    assert support_button.text == "🆘 Написать в поддержку"
    parsed_url = urlsplit(support_button.url)
    assert f"{parsed_url.scheme}://{parsed_url.netloc}{parsed_url.path}" == (
        "https://t.me/support_account"
    )
    support_text = parse_qs(parsed_url.query)["text"][0]
    assert "+" not in parsed_url.query
    assert "%20" in parsed_url.query
    assert "Здравствуйте! Нужна помощь" in support_text
    assert "Onboarding session ID: session-id" in support_text
    assert "Payment ID: provider-payment-id" in support_text
    assert "Telegram ID: 123456" in support_text


def test_payment_keyboard_offers_session_cancellation() -> None:
    onboarding_id = str(uuid4())
    markup = get_payment_keyboard(
        onboarding_id,
        "https://yookassa.example/checkout",
        "provider-payment-id",
        123456,
    )

    session_cancel = markup.inline_keyboard[1][0]
    assert session_cancel.text == "Отменить подключение"
    assert session_cancel.callback_data == f"oc:r:{onboarding_id.replace('-', '')}"
    assert len(session_cancel.callback_data.encode("utf-8")) <= 64


def test_main_menu_matches_cabinet_layout_and_primary_connect_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "bot.keyboards.onboarding_keyboards.bot_config",
        SimpleNamespace(support_url="https://t.me/appointme_support"),
    )
    markup = get_main_menu_keyboard()

    assert [
        [button.text for button in row]
        for row in markup.inline_keyboard
    ] == [
        ["＋ Подключиться"],
        ["⌂ Мои бизнесы", "₽ История платежей"],
        ["ⓘ О сервисе", "? Поддержка"],
    ]
    assert markup.inline_keyboard[0][0].callback_data == "cabinet:connect"
    assert markup.inline_keyboard[0][0].style == ButtonStyle.PRIMARY
    assert markup.inline_keyboard[1][0].callback_data == "cabinet:list"
    assert markup.inline_keyboard[1][1].callback_data == "cabinet:history"
    assert markup.inline_keyboard[2][0].callback_data == "cabinet:about"
    assert markup.inline_keyboard[2][1].url == "https://t.me/appointme_support"


def test_cancel_session_confirmation_carries_session_and_payment_message_id() -> None:
    onboarding_id = str(uuid4())

    markup = get_cancel_session_confirmation_keyboard(onboarding_id, 456)

    confirm_data = markup.inline_keyboard[0][0].callback_data
    keep_data = markup.inline_keyboard[0][1].callback_data
    compact_id = onboarding_id.replace("-", "")
    assert confirm_data == f"oc:c:{compact_id}:456"
    assert keep_data == f"oc:k:{compact_id}"
    assert len(confirm_data.encode("utf-8")) <= 64
    assert len(keep_data.encode("utf-8")) <= 64


def test_activation_support_button_uses_configured_support_url_and_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "bot.keyboards.onboarding_keyboards.bot_config",
        SimpleNamespace(support_url="https://t.me/support_account"),
    )

    markup = get_support_keyboard(
        "Здравствуйте! Нужна помощь с подключением.",
        "session-id",
    )

    support_url = urlsplit(markup.inline_keyboard[1][0].url)
    assert f"{support_url.scheme}://{support_url.netloc}{support_url.path}" == (
        "https://t.me/support_account"
    )
    support_query = parse_qs(support_url.query)
    assert support_query["text"] == ["Здравствуйте! Нужна помощь с подключением."]


@pytest.mark.asyncio
async def test_payment_message_includes_activation_wait_and_support_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    flow_state = FakeState(
        {
            "flow_message_id": 77,
            "flow_chat_id": 123,
        },
        OnboardingStates.waiting_for_payment,
    )
    message = SimpleNamespace(
        chat=SimpleNamespace(id=123),
        bot=SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="onboarding_bot")),
            edit_message_text=AsyncMock(),
        ),
        answer=AsyncMock(),
    )
    monkeypatch.setattr(
        "bot.keyboards.onboarding_keyboards.bot_config",
        SimpleNamespace(support_url="https://t.me/support_account"),
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "create_payment",
        AsyncMock(
            return_value={
                "status": "pending",
                "confirmation_url": "https://yookassa.example/checkout",
                "provider_payment_id": "provider-payment-id",
            }
        ),
    )

    await handlers._request_payment(
        message,
        flow_state,
        onboarding_id,
        123,
    )

    message.bot.edit_message_text.assert_awaited_once()
    assert message.answer.await_count == 0
    text = message.bot.edit_message_text.await_args.kwargs["text"]
    assert "в течение 1–2 минут" in text
    markup = message.bot.edit_message_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].url == "https://yookassa.example/checkout"
    support_text = parse_qs(urlsplit(markup.inline_keyboard[2][0].url).query)["text"][0]
    assert f"Onboarding session ID: {onboarding_id}" in support_text
    assert "Payment ID: provider-payment-id" in support_text
    assert "Telegram ID: 123" in support_text


@pytest.mark.asyncio
async def test_end_time_must_be_later_than_start() -> None:
    state = FakeState(
        {
            "working_hours_start": "09:30",
            "selected_time_target": "end",
            "selected_time_hour": 9,
        },
        OnboardingStates.selecting_working_hours_end_minute,
    )
    callback = FakeCallback("onboarding:time:minute:end:9:15")

    await handlers.select_working_minute(callback, state)

    assert "working_hours_end" not in state.data
    callback.answer.assert_awaited_once_with(
        "Время окончания должно быть позже начала.",
        show_alert=True,
    )


def test_plan_buttons_show_api_prices_and_use_primary_style() -> None:
    plans = [
        {
            "id": str(uuid4()),
            "code": "starter",
            "name": "Starter",
            "price": "0.00",
            "currency": "RUB",
        },
        {
            "id": str(uuid4()),
            "code": "growth",
            "name": "Growth",
            "price": "1499.00",
            "currency": "RUB",
        },
        {
            "id": str(uuid4()),
            "code": "global",
            "name": "Global",
            "price": "3999.50",
            "currency": "USD",
        },
    ]
    buttons = [
        row[0]
        for row in get_plan_keyboard(plans).inline_keyboard[:3]
    ]

    assert [button.text for button in buttons] == [
        "Starter — Бесплатно",
        "Growth — 1 499 ₽",
        "Global — 3 999,50 USD",
    ]
    assert [
        button.callback_data for button in buttons
    ] == [f"onboarding:plan:{plan['id']}" for plan in plans]
    assert all(button.style == "primary" for button in buttons)


@pytest.mark.asyncio
async def test_cancel_requires_confirmation_and_keeps_flow_state() -> None:
    state = FakeState(
        {"business_name": "Studio"},
        OnboardingStates.selecting_plan,
    )
    callback = FakeCallback("onboarding:cancel")

    await handlers.cancel_flow(callback, state)

    assert state.current_state == OnboardingStates.selecting_plan.state
    assert state.data["business_name"] == "Studio"
    assert callback.message.answer.await_count == 0
    sent_keyboard = callback.message.edit_text.await_args.kwargs["reply_markup"]
    assert sent_keyboard.inline_keyboard[0][0].callback_data == "onboarding:cancel:confirm"


@pytest.mark.asyncio
async def test_back_from_plan_returns_to_weekend_selection() -> None:
    state = FakeState(
        {
            "working_hours_start": "09:00",
            "working_hours_end": "18:00",
            "weekend_days": [5],
        },
        OnboardingStates.selecting_plan,
    )
    callback = FakeCallback("onboarding:back")

    await handlers.go_to_previous_step(callback, state)

    assert state.current_state == OnboardingStates.selecting_weekend_days.state
    assert "Выберите дни" in callback.message.edit_text.await_args.args[0]


@pytest.mark.asyncio
async def test_cancel_payment_calls_api_and_displays_retry_payment_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uuid import uuid4

    onboarding_id = uuid4()
    callback = FakeCallback(f"onboarding:cancel-payment:{onboarding_id}")
    callback.from_user = SimpleNamespace(id=123)
    cancel_payment = AsyncMock(
        return_value={
            "provider_payment_id": "provider-payment-1",
            "status": "canceled",
            "cancelled": True,
        }
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "cancel_payment",
        cancel_payment,
    )

    await handlers.cancel_payment(callback)

    cancel_payment.assert_awaited_once_with(
        onboarding_id,
        owner_tg_id=123,
    )
    assert "Платёж отменён" in callback.message.edit_text.await_args.args[0]
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    assert (
        markup.inline_keyboard[0][0].callback_data
        == f"onboarding:retry-payment:{onboarding_id}"
    )


@pytest.mark.asyncio
async def test_cancel_payment_reports_already_paid_without_retry_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uuid import uuid4

    onboarding_id = uuid4()
    callback = FakeCallback(f"onboarding:cancel-payment:{onboarding_id}")
    callback.from_user = SimpleNamespace(id=123)
    monkeypatch.setattr(
        handlers.onboarding_api,
        "cancel_payment",
        AsyncMock(
            return_value={
                "provider_payment_id": "provider-payment-1",
                "status": "paid",
                "cancelled": False,
            }
        ),
    )

    await handlers.cancel_payment(callback)

    assert "уже прошёл" in callback.message.edit_text.await_args.args[0]
    assert callback.message.edit_text.await_args.kwargs["reply_markup"] is None


@pytest.mark.asyncio
async def test_cancel_pending_payment_keeps_payment_link_and_removes_cancel_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    monkeypatch.setattr(
        "bot.keyboards.onboarding_keyboards.bot_config",
        SimpleNamespace(support_url="https://t.me/support_account"),
    )
    markup = get_payment_keyboard(
        str(onboarding_id),
        "https://yookassa.example/checkout",
        "provider-payment-pending",
        123,
    )
    message = SimpleNamespace(
        reply_markup=markup,
        edit_text=AsyncMock(),
    )
    callback = FakeCallback(
        f"onboarding:cancel-payment:{onboarding_id}",
        message=message,
    )
    callback.from_user = SimpleNamespace(id=123)
    monkeypatch.setattr(
        handlers.onboarding_api,
        "cancel_payment",
        AsyncMock(
            return_value={
                "provider_payment_id": "provider-payment-pending",
                "status": "pending",
                "cancelled": False,
            }
        ),
    )

    await handlers.cancel_payment(callback)

    text = message.edit_text.await_args.args[0]
    assert "ещё ожидает оплаты" in text
    assert "не создавайте новый платёж" in text
    updated_markup = message.edit_text.await_args.kwargs["reply_markup"]
    buttons = [
        button
        for row in updated_markup.inline_keyboard
        for button in row
    ]
    assert len(buttons) == 3
    assert buttons[0].url == "https://yookassa.example/checkout"
    assert buttons[1].text == "Отменить подключение"
    assert buttons[1].callback_data == f"oc:r:{onboarding_id.hex}"
    assert buttons[2].text == "🆘 Написать в поддержку"


@pytest.mark.asyncio
async def test_start_shows_main_menu_and_profile_lists_businesses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "bot.keyboards.onboarding_keyboards.bot_config",
        SimpleNamespace(support_url="https://t.me/appointme_support"),
    )
    get_or_create_user = AsyncMock(return_value={"telegram_id": 123})
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_or_create_user",
        get_or_create_user,
    )
    dashboard_summary = AsyncMock(
        return_value={
            "business_count": 0,
            "active_subscription_count": 0,
            "next_subscription_end": None,
        }
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_business_account_dashboard",
        dashboard_summary,
    )
    message = SimpleNamespace(
        answer=AsyncMock(),
        from_user=SimpleNamespace(
            id=123,
            username="owner",
            first_name="Alex",
            last_name=None,
        ),
    )

    await handlers.cmd_start(message)

    get_or_create_user.assert_awaited_once_with(
        owner_tg_id=123,
        username="owner",
        first_name="Alex",
        last_name=None,
    )
    assert "Добро пожаловать, <b>Alex</b>" in message.answer.await_args.args[0]
    assert "Бизнесы: <b>0</b>" in message.answer.await_args.args[0]
    assert "Активные подписки: <b>0</b>" in message.answer.await_args.args[0]
    assert [
        button.text
        for row in message.answer.await_args.kwargs["reply_markup"].inline_keyboard
        for button in row
    ] == [
        "＋ Подключиться",
        "⌂ Мои бизнесы",
        "₽ История платежей",
        "ⓘ О сервисе",
        "? Поддержка",
    ]

    assert dashboard_summary.await_count == 1


@pytest.mark.asyncio
async def test_dashboard_counts_only_current_active_subscriptions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    future_end = "2026-11-15T00:00:00+00:00"
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_business_account_dashboard",
        AsyncMock(
            return_value={
                "business_count": 3,
                "active_subscription_count": 1,
                "next_subscription_end": future_end,
            }
        ),
    )

    text = await handlers._dashboard_text(123, "<Alex>")

    assert "Добро пожаловать, <b>&lt;Alex&gt;</b>" in text
    assert "Бизнесы: <b>3</b>" in text
    assert "Активные подписки: <b>1</b>" in text
    assert "Ближайшее окончание: <b>15.11.2026</b>" in text


@pytest.mark.asyncio
async def test_connect_menu_button_starts_onboarding_flow() -> None:
    flow_message = SimpleNamespace(
        message_id=77,
        chat=SimpleNamespace(id=123),
    )
    message = SimpleNamespace(answer=AsyncMock(return_value=flow_message))
    state = FakeState()

    await handlers.connect_from_menu(message, state)

    assert state.current_state == OnboardingStates.entering_business_name.state
    assert "Как называется ваш бизнес?" in message.answer.await_args.args[0]
    assert state.data["flow_message_id"] == 77
    assert state.data["flow_chat_id"] == 123


@pytest.mark.asyncio
async def test_business_name_input_edits_existing_flow_screen() -> None:
    state = FakeState(
        {
            "flow_message_id": 77,
            "flow_chat_id": 123,
        },
        OnboardingStates.entering_business_name,
    )
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    message = SimpleNamespace(
        text="Studio",
        chat=SimpleNamespace(id=123),
        bot=bot,
        answer=AsyncMock(),
        delete=AsyncMock(),
        from_user=SimpleNamespace(id=123),
    )

    await handlers.process_business_name(message, state)

    bot.edit_message_text.assert_awaited_once()
    assert message.answer.await_count == 0
    assert "Начало рабочего дня" in bot.edit_message_text.await_args.kwargs["text"]
    assert state.current_state == (
        OnboardingStates.selecting_working_hours_start_hour.state
    )


@pytest.mark.asyncio
async def test_session_cancel_request_asks_for_confirmation() -> None:
    onboarding_id = uuid4()
    message = SimpleNamespace(
        answer=AsyncMock(),
        edit_text=AsyncMock(),
        message_id=456,
    )
    callback = FakeCallback(
        f"oc:r:{onboarding_id.hex}",
        message=message,
    )

    await handlers.request_session_cancellation(callback)

    prompt = message.edit_text.await_args.args[0]
    assert "Отменить подключение?" in prompt
    assert "YooKassa" in prompt
    assert message.answer.await_count == 0
    markup = message.edit_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].callback_data.endswith(":456")


@pytest.mark.asyncio
async def test_confirm_session_cancellation_disables_old_payment_keyboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    payment_message_id = 99
    chat = SimpleNamespace(id=123)
    confirmation_message = SimpleNamespace(
        chat=chat,
        answer=AsyncMock(),
        edit_text=AsyncMock(),
    )
    bot = SimpleNamespace(edit_message_reply_markup=AsyncMock())
    callback = FakeCallback(
        f"oc:c:{onboarding_id.hex}:{payment_message_id}",
        message=confirmation_message,
    )
    callback.bot = bot
    callback.from_user = SimpleNamespace(id=123)
    cancel_session = AsyncMock(
        return_value={"success": True, "status": "CANCELED"}
    )
    monkeypatch.setattr(handlers.onboarding_api, "cancel_session", cancel_session)

    await handlers.confirm_session_cancellation(callback)

    cancel_session.assert_awaited_once_with(onboarding_id, owner_tg_id=123)
    bot.edit_message_reply_markup.assert_awaited_once_with(
        chat_id=123,
        message_id=payment_message_id,
        reply_markup=None,
    )
    assert "Сессия подключения отменена" in (
        confirmation_message.edit_text.await_args.args[0]
    )
    assert confirmation_message.answer.await_count == 0


@pytest.mark.asyncio
async def test_retry_activation_failure_returns_standard_message_and_support_keyboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    message = SimpleNamespace(
        answer=AsyncMock(),
        edit_text=AsyncMock(),
        edit_reply_markup=AsyncMock(),
    )
    callback = FakeCallback(
        f"onboarding:retry-activation:{onboarding_id}",
        message=message,
    )
    callback.from_user = SimpleNamespace(id=123)
    callback.bot = SimpleNamespace(
        get_me=AsyncMock(return_value=SimpleNamespace(username="onboarding_bot"))
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_session",
        AsyncMock(
            return_value={
                "owner_tg_id": callback.from_user.id,
                "bot_id": 456,
                "business_id": 789,
            }
        ),
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "retry",
        AsyncMock(
            side_effect=handlers.OnboardingAPIError(
                "gateway unavailable",
                status=502,
                error_code="bot_activation_failed",
            )
        ),
    )
    monkeypatch.setattr(
        "bot.keyboards.onboarding_keyboards.bot_config",
        SimpleNamespace(support_url="https://t.me/support_account"),
    )

    await handlers.retry_activation(callback)

    response_text = message.edit_text.await_args.args[0]
    assert "⚠️ <b>Оплата прошла, но бот не запущен</b>" in response_text
    assert "обязательно обратитесь в поддержку" in response_text
    assert message.answer.await_count == 0
    keyboard = message.edit_text.await_args.kwargs["reply_markup"]
    assert keyboard.inline_keyboard[0][0].text == "🔄 Повторить активацию"
    assert keyboard.inline_keyboard[0][0].callback_data == (
        f"onboarding:retry-activation:{onboarding_id}"
    )
    assert keyboard.inline_keyboard[1][0].text == "🆘 Связаться с поддержкой"
    support_text = parse_qs(
        urlsplit(keyboard.inline_keyboard[1][0].url).query
    )["text"][0]
    assert f"Onboarding session ID: {onboarding_id}" in support_text
    assert "Telegram ID: 123" in support_text
    assert "Telegram Bot ID: 456" in support_text
    assert "Business ID: 789" in support_text
