from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import aiohttp
import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest

from app.exceptions.custom_exceptions import BotAlreadyRegisteredError
from app.services.onboarding import OnboardingService
from bot.handlers import onboarding_handlers
from bot.states.onboarding_states import OnboardingStates
from bot.utils.onboarding_api import OnboardingAPI, OnboardingAPIError


@pytest.mark.asyncio
async def test_onboarding_api_preserves_structured_error_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        status = 409

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def json(self):
            return {
                "error": "bot_already_registered",
                "message": "Telegram bot is already registered",
            }

    class FakeSession:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def request(self, *_args, **_kwargs):
            return FakeResponse()

    monkeypatch.setattr(aiohttp, "ClientSession", FakeSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    with pytest.raises(OnboardingAPIError) as exc_info:
        await api._request("POST", "/provision")

    assert exc_info.value.status == 409
    assert exc_info.value.error_code == "bot_already_registered"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "gateway_error_body",
    [
        {
            "error": "bot_already_registered",
            "message": "Telegram bot is already registered",
        },
        {"detail": "Conflict"},
    ],
)
async def test_bot_already_registered_error_is_preserved_by_onboarding_service(
    gateway_error_body: dict,
) -> None:
    onboarding_id = uuid4()
    session = SimpleNamespace(
        business_account_id=None,
        owner_tg_id=123,
        business_name="Test business",
        working_hours_start=SimpleNamespace(strftime=lambda _format: "09:00"),
        working_hours_end=SimpleNamespace(strftime=lambda _format: "18:00"),
        weekend_days=[],
        plan="Pro",
    )
    repository = SimpleNamespace(
        update_status=AsyncMock(),
        get_by_id=AsyncMock(return_value=session),
        set_business_id=AsyncMock(),
        fail=AsyncMock(),
        session=SimpleNamespace(commit=AsyncMock()),
    )
    backend = SimpleNamespace(
        create_business=AsyncMock(
            return_value=SimpleNamespace(business_id=42, api_key="business-key")
        )
    )
    response = httpx.Response(
        409,
        json=gateway_error_body,
    )
    gateway = SimpleNamespace(
        register_bot=AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "Conflict",
                request=httpx.Request("POST", "http://gateway.test"),
                response=response,
            )
        )
    )
    backend_context = MagicMock()
    backend_context.__aenter__ = AsyncMock(return_value=backend)
    gateway_context = MagicMock()
    gateway_context.__aenter__ = AsyncMock(return_value=gateway)
    service = OnboardingService(
        repo=repository,  # type: ignore[arg-type]
        payment_service=None,  # type: ignore[arg-type]
        user_service=None,  # type: ignore[arg-type]
        business_account_service=SimpleNamespace(
            get_by_bot_tg_id=AsyncMock(return_value=None)
        ),  # type: ignore[arg-type]
        plan_service=SimpleNamespace(
            get_by_identifier=AsyncMock(
                return_value=SimpleNamespace(
                    name="Pro",
                    price=1499,
                    duration_days=30,
                    is_active=True,
                )
            )
        ),  # type: ignore[arg-type]
        session=None,  # type: ignore[arg-type]
        backend_client=backend_context,  # type: ignore[arg-type]
        gateway_client=gateway_context,  # type: ignore[arg-type]
        publisher=None,  # type: ignore[arg-type]
    )

    with pytest.raises(BotAlreadyRegisteredError):
        await service.provision_business(
            onboarding_id,
            "telegram-token",
            bot_tg_id=456,
        )

    repository.fail.assert_awaited_once_with(onboarding_id)
    repository.set_business_id.assert_awaited_once_with(onboarding_id, 42)


@pytest.mark.asyncio
async def test_bot_does_not_treat_arbitrary_conflict_as_registered_bot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = str(uuid4())
    message = SimpleNamespace(
        text="telegram-token",
        from_user=SimpleNamespace(id=123),
        delete=AsyncMock(),
        answer=AsyncMock(),
    )
    state = SimpleNamespace(
        get_data=AsyncMock(return_value={"onboarding_id": onboarding_id}),
        set_state=AsyncMock(),
    )
    monkeypatch.setattr(
        onboarding_handlers,
        "_get_submitted_bot_tg_id",
        AsyncMock(return_value=456),
    )
    monkeypatch.setattr(
        onboarding_handlers.onboarding_api,
        "provision_business",
        AsyncMock(
            side_effect=OnboardingAPIError(
                "Onboarding API returned HTTP 409",
                status=409,
            )
        ),
    )

    await onboarding_handlers.process_bot_token(message, state)

    message.answer.assert_awaited_once()
    assert "уже зарегистрирован" not in message.answer.await_args.args[0]
    assert "Не удалось" in message.answer.await_args.args[0]
    state.set_state.assert_awaited_once_with(
        OnboardingStates.entering_bot_token
    )


@pytest.mark.asyncio
async def test_activation_retry_keeps_retryable_message_when_gateway_is_still_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    onboarding_id = uuid4()
    message = SimpleNamespace(
        edit_text=AsyncMock(
            side_effect=TelegramBadRequest(
                method="editMessageText",
                message=(
                    "message is not modified: specified new message content and "
                    "reply markup are exactly the same as a current content and "
                    "reply markup of the message"
                ),
            )
        )
    )
    callback = SimpleNamespace(
        data=f"onboarding:retry-activation:{onboarding_id}",
        from_user=SimpleNamespace(id=123),
        message=message,
        bot=SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="onboarding_bot"))
        ),
        answer=AsyncMock(),
    )
    retry = AsyncMock(
        side_effect=OnboardingAPIError(
            "Gateway is unavailable",
            status=502,
            error_code="bot_activation_failed",
        )
    )
    monkeypatch.setattr(
        onboarding_handlers.onboarding_api,
        "get_session",
        AsyncMock(
            return_value={
                "owner_tg_id": 123,
                "bot_id": 456,
                "business_id": 789,
            }
        ),
    )
    monkeypatch.setattr(onboarding_handlers.onboarding_api, "retry", retry)

    await onboarding_handlers.retry_activation(callback)

    retry.assert_awaited_once_with(
        onboarding_id,
        "https://t.me/onboarding_bot",
        owner_tg_id=123,
    )
    message.edit_text.assert_awaited_once()
    callback.answer.assert_awaited_once_with(
        "Активация пока не завершена. Проверьте Gateway и попробуйте ещё раз.",
        show_alert=True,
    )
