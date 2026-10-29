import base64
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import NAMESPACE_URL, uuid5, uuid4

import pytest

from bot.handlers import onboarding_handlers as handlers
from bot.utils.onboarding_api import OnboardingAPIError


class FakeMessage:
    def __init__(self, *, user_id: int = 123) -> None:
        self.from_user = SimpleNamespace(id=user_id)
        self.answer = AsyncMock()
        self.edit_text = AsyncMock()


class FakeState:
    def __init__(self, data: dict | None = None) -> None:
        self.data = data or {}
        self.update_data = AsyncMock(side_effect=self._update_data)

    async def get_data(self) -> dict:
        return self.data.copy()

    async def _update_data(self, **kwargs) -> None:
        self.data.update(kwargs)


class FakeCallback:
    def __init__(
        self,
        data: str,
        *,
        user_id: int = 123,
        message: FakeMessage | None = None,
    ) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.message = message or FakeMessage(user_id=user_id)
        self.bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="appointme_bot"))
        )
        self.answer = AsyncMock()


@pytest.mark.asyncio
async def test_profile_shows_helpful_empty_business_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_or_create_user",
        AsyncMock(return_value={"telegram_id": 123}),
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_business_account_dashboard",
        AsyncMock(
            return_value={
                "business_count": 0,
                "active_subscription_count": 0,
                "next_subscription_end": None,
            }
        ),
    )
    monkeypatch.setattr(
        "bot.keyboards.onboarding_keyboards.bot_config",
        SimpleNamespace(support_url="https://t.me/appointme_support"),
    )
    message = FakeMessage()

    await handlers.profile(message, FakeState())

    message.answer.assert_awaited_once()
    text = message.answer.await_args.args[0]
    assert "AppointMe" in text
    assert "Бизнесы: <b>0</b>" in text
    assert "Активные подписки: <b>0</b>" in text


@pytest.mark.asyncio
async def test_business_screen_displays_details_and_stable_renewal_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    subscription_id = uuid4()
    period_end = (datetime.now(timezone.utc) + timedelta(days=20)).isoformat()
    details = {
        "business_account": {
            "id": str(account_id),
            "business_name": "<Studio>",
            "bot_username": "appointme_connect_bot",
        },
        "subscription": {
            "id": str(subscription_id),
            "status": "active",
            "current_period_end": period_end,
            "started_at": period_end,
        },
        "plan": {
            "name": "Pro",
            "price": "1499.00",
        },
    }
    get_details = AsyncMock(return_value=details)
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_business_account",
        get_details,
    )
    callback = FakeCallback(f"cabinet:business:{account_id}")

    await handlers.cabinet_business(callback, FakeState())

    get_details.assert_awaited_once_with(account_id, owner_tg_id=123)
    text = callback.message.edit_text.await_args.args[0]
    assert "&lt;Studio&gt;" in text
    assert "https://t.me/appointme_connect_bot" in text
    assert "Pro" in text
    assert "Активна" in text
    assert "🏢" not in text
    assert "🤖" not in text
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    renewal_callback = markup.inline_keyboard[0][0].callback_data
    assert renewal_callback is not None
    assert len(renewal_callback.encode("utf-8")) <= 64
    assert renewal_callback.startswith("cabinet:renew:")

    same_screen, same_key = handlers._business_details_text(details)
    assert same_screen == text
    assert same_key is not None
    expected_key = uuid5(
        NAMESPACE_URL,
        f"appointme-renewal:{account_id}:{subscription_id}:{period_end}",
    )
    compact_key = base64.urlsafe_b64encode(expected_key.bytes).decode("ascii").rstrip("=")
    assert renewal_callback.endswith(compact_key)
    assert same_key == expected_key


@pytest.mark.asyncio
async def test_business_list_shows_count_and_quiet_status_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    monkeypatch.setattr(
        handlers.onboarding_api,
        "list_business_accounts",
        AsyncMock(
            return_value={
                "business_accounts": [
                    {
                        "id": str(account_id),
                        "business_name": "North Studio",
                        "status": "active",
                    }
                ]
            }
        ),
    )
    callback = FakeCallback("cabinet:list")

    await handlers.cabinet_list(callback, FakeState())

    text = callback.answer.await_args.args[0]
    assert "Мои бизнесы" in text
    assert "Всего: <b>1</b>" in text
    assert "💼" not in text
    keyboard = callback.answer.await_args.kwargs["reply_markup"]
    assert keyboard.inline_keyboard[0][0].text == "⌂ North Studio  ·  Активен"
    assert keyboard.inline_keyboard[0][0].callback_data == (
        f"cabinet:business:{account_id}"
    )


@pytest.mark.asyncio
async def test_renewal_uses_stable_key_and_sends_payment_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    idempotency_key = uuid4()
    encoded_account = base64.urlsafe_b64encode(account_id.bytes).decode("ascii").rstrip("=")
    encoded_key = base64.urlsafe_b64encode(idempotency_key.bytes).decode("ascii").rstrip("=")
    payload = f"cabinet:renew:{encoded_account}:{encoded_key}"
    renew = AsyncMock(
        return_value={
            "payment_response": {
                "status": "pending",
                "confirmation_url": "https://payment.example/checkout",
            }
        }
    )
    monkeypatch.setattr(handlers.onboarding_api, "renew_subscription", renew)
    callback = FakeCallback(payload)

    await handlers.cabinet_renew(callback)

    renew.assert_awaited_once_with(
        account_id,
        "https://t.me/appointme_bot",
        owner_tg_id=123,
        idempotency_key=str(idempotency_key),
    )
    assert "Завершите оплату" in callback.message.edit_text.await_args.args[0]
    markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].url == "https://payment.example/checkout"


@pytest.mark.asyncio
async def test_payment_history_shows_only_the_five_latest_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    payments = [
        {
            "created_at": (datetime(2026, 1, 1, tzinfo=timezone.utc) - timedelta(days=i)).isoformat(),
            "amount": "1499.00",
            "currency": "RUB",
            "payment_type": "renewal",
            "status": "paid" if i == 0 else "pending",
        }
        for i in range(6)
    ]
    get_payments = AsyncMock(return_value={"payments": payments})
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_business_account_payments",
        get_payments,
    )
    callback = FakeCallback(f"cabinet:payments:{account_id}")

    await handlers.cabinet_payments(callback, FakeState())

    get_payments.assert_awaited_once_with(
        account_id,
        owner_tg_id=123,
        offset=0,
        limit=5,
    )
    text = callback.message.edit_text.await_args.args[0]
    assert text.count("Продление") == 5
    assert "Оплачен" in text
    assert "Ожидает оплаты" in text
    assert "💳" not in text
    assert "💳" not in text


@pytest.mark.asyncio
async def test_payment_history_pages_are_cached_until_leaving_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()

    def payment(index: int) -> dict[str, str]:
        return {
            "created_at": (
                datetime(2026, 1, 1, tzinfo=timezone.utc)
                - timedelta(days=index)
            ).isoformat(),
            "amount": "1499.00",
            "currency": "RUB",
            "payment_type": "renewal",
            "status": "paid",
        }

    first_page = [payment(i) for i in range(5)]
    second_page = [payment(i) for i in range(5, 7)]
    get_payments = AsyncMock(
        side_effect=[
            {"payments": first_page},
            {"payments": second_page},
        ]
    )
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_business_account_payments",
        get_payments,
    )
    state = FakeState({"unrelated_fsm_value": "keep"})

    first_callback = FakeCallback(f"cabinet:payments:{account_id}")
    await handlers.cabinet_payments(first_callback, state)
    first_keyboard = first_callback.message.edit_text.await_args.kwargs[
        "reply_markup"
    ]
    assert first_keyboard.inline_keyboard[0][0].callback_data == (
        f"cabinet:payments-page:{account_id}:5"
    )

    next_callback = FakeCallback(
        f"cabinet:payments-page:{account_id}:5",
    )
    await handlers.cabinet_payment_history_page(next_callback, state)
    next_keyboard = next_callback.message.edit_text.await_args.kwargs[
        "reply_markup"
    ]
    assert next_keyboard.inline_keyboard[0][0].callback_data == (
        f"cabinet:payments-page:{account_id}:0"
    )
    assert len(next_keyboard.inline_keyboard[0]) == 1
    assert "Страница 2" in next_callback.message.edit_text.await_args.args[0]

    previous_callback = FakeCallback(
        f"cabinet:payments-page:{account_id}:0",
    )
    await handlers.cabinet_payment_history_page(previous_callback, state)

    assert get_payments.await_count == 2
    assert get_payments.await_args_list[0].kwargs == {
        "owner_tg_id": 123,
        "offset": 0,
        "limit": 5,
    }
    assert get_payments.await_args_list[1].kwargs == {
        "owner_tg_id": 123,
        "offset": 5,
        "limit": 5,
    }
    assert "unrelated_fsm_value" in state.data

    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_business_account",
        AsyncMock(
            return_value={
                "business_account": {
                    "id": str(account_id),
                    "business_name": "Studio",
                    "status": "active",
                },
                "subscription": None,
                "plan": None,
            }
        ),
    )
    await handlers.cabinet_business(
        FakeCallback(f"cabinet:business:{account_id}"),
        state,
    )

    assert state.data[handlers.PAYMENT_HISTORY_CACHE_KEY] is None
    assert state.data["unrelated_fsm_value"] == "keep"


@pytest.mark.asyncio
async def test_dashboard_payment_history_prompts_for_business_when_multiple_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_id = uuid4()
    second_id = uuid4()
    monkeypatch.setattr(
        handlers.onboarding_api,
        "list_business_accounts",
        AsyncMock(
            return_value={
                "business_accounts": [
                    {"id": str(first_id), "business_name": "Studio A"},
                    {"id": str(second_id), "business_name": "Studio B"},
                ]
            }
        ),
    )
    callback = FakeCallback("cabinet:history")
    state = FakeState()

    await handlers.cabinet_payment_accounts(callback, state)

    assert "Выберите бизнес" in callback.message.edit_text.await_args.args[0]
    keyboard = callback.message.edit_text.await_args.kwargs["reply_markup"]
    assert [row[0].text for row in keyboard.inline_keyboard] == [
        "₽ Studio A",
        "₽ Studio B",
        "‹ В кабинет",
    ]
    assert keyboard.inline_keyboard[0][0].callback_data == (
        f"cabinet:payments:{first_id}"
    )
    assert keyboard.inline_keyboard[1][0].callback_data == (
        f"cabinet:payments:{second_id}"
    )


@pytest.mark.asyncio
async def test_dashboard_payment_history_opens_single_business_directly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    monkeypatch.setattr(
        handlers.onboarding_api,
        "list_business_accounts",
        AsyncMock(
            return_value={
                "business_accounts": [
                    {"id": str(account_id), "business_name": "Studio"}
                ]
            }
        ),
    )
    payments = AsyncMock(return_value={"payments": []})
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_business_account_payments",
        payments,
    )
    callback = FakeCallback("cabinet:history")

    await handlers.cabinet_payment_accounts(callback, FakeState())

    payments.assert_awaited_once_with(
        account_id,
        owner_tg_id=123,
        offset=0,
        limit=5,
    )
    assert "На этой странице платежей нет" in callback.message.edit_text.await_args.args[0]


@pytest.mark.asyncio
async def test_canceled_renewal_offers_a_new_idempotent_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    old_key = uuid4()
    encoded_account = base64.urlsafe_b64encode(account_id.bytes).decode("ascii").rstrip("=")
    encoded_key = base64.urlsafe_b64encode(old_key.bytes).decode("ascii").rstrip("=")
    callback = FakeCallback(f"cabinet:renew:{encoded_account}:{encoded_key}")
    monkeypatch.setattr(
        handlers.onboarding_api,
        "renew_subscription",
        AsyncMock(return_value={"payment_response": {"status": "canceled"}}),
    )

    await handlers.cabinet_renew(callback)

    retry_data = callback.message.edit_text.await_args.kwargs[
        "reply_markup"
    ].inline_keyboard[0][0].callback_data
    assert retry_data.startswith("cabinet:renew:")
    assert retry_data != callback.data
    assert len(retry_data.encode("utf-8")) <= 64


@pytest.mark.asyncio
async def test_cabinet_shows_api_errors_without_hiding_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        handlers.onboarding_api,
        "get_business_account_dashboard",
        AsyncMock(
            side_effect=OnboardingAPIError(
                "Billing is unavailable",
                status=503,
            )
        ),
    )
    message = FakeMessage()

    await handlers.profile(message, FakeState())

    assert "временно недоступен" in message.answer.await_args.args[0].lower()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("pending", "Ожидает оплаты"),
        ("expired", "Истекла"),
        ("failed", "Не удалось активировать"),
    ],
)
def test_subscription_statuses_are_translated(status: str, expected: str) -> None:
    assert handlers._subscription_status_text(status, None) == expected


def test_active_subscription_past_period_end_is_displayed_as_expired() -> None:
    period_end = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

    assert handlers._subscription_status_text("active", period_end) == "Истекла"
