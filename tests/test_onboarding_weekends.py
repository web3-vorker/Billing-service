from datetime import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.schemas.onboarding import OnboardingSessionRequest
from app.services.onboarding import OnboardingService
from bot.keyboards.onboarding_keyboards import get_weekend_days_keyboard


def test_onboarding_session_validates_and_deduplicates_weekend_days() -> None:
    session = OnboardingSessionRequest(
        owner_tg_id=123,
        business_name="Test business",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[6, 5, 6],
        plan="Pro",
    )

    assert session.weekend_days == [5, 6]

    with pytest.raises(ValidationError, match="values from 0 to 6"):
        OnboardingSessionRequest(
            owner_tg_id=123,
            business_name="Test business",
            working_hours_start="09:00",
            working_hours_end="18:00",
            weekend_days=[7],
            plan="Pro",
        )


def test_weekend_keyboard_displays_selected_days() -> None:
    keyboard = get_weekend_days_keyboard([5, 6])
    buttons = [button for row in keyboard.inline_keyboard for button in row]
    by_callback = {button.callback_data: button.text for button in buttons}

    assert by_callback["onboarding:weekend:toggle:5"].startswith("✅ Суббота")
    assert by_callback["onboarding:weekend:toggle:6"].startswith("✅ Воскресенье")
    assert by_callback["onboarding:weekend:done"] == "Продолжить"


@pytest.mark.asyncio
async def test_provision_sends_hh_mm_times_and_selected_weekend_days() -> None:
    onboarding_id = uuid4()
    session = SimpleNamespace(
        user_id=uuid4(),
        business_account_id=None,
        owner_tg_id=123,
        business_name="Test business",
        working_hours_start=time(9),
        working_hours_end=time(21),
        weekend_days=[5, 6],
        plan="Pro",
    )
    repository = SimpleNamespace(
        update_status=AsyncMock(),
        get_by_id=AsyncMock(return_value=session),
        set_business_id=AsyncMock(),
        set_bot_id=AsyncMock(),
        set_business_account_id=AsyncMock(),
        session=SimpleNamespace(commit=AsyncMock()),
    )
    backend = SimpleNamespace(
        create_business=AsyncMock(
            return_value=SimpleNamespace(business_id=42, api_key="business-key")
        )
    )
    gateway = SimpleNamespace(
        register_bot=AsyncMock(
            return_value=SimpleNamespace(
                bot_tg_id=456,
                bot_username="test_bot",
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
        user_service=SimpleNamespace(
            get_by_id=AsyncMock(return_value=SimpleNamespace(id=session.user_id))
        ),  # type: ignore[arg-type]
        business_account_service=SimpleNamespace(
            get_by_bot_tg_id=AsyncMock(return_value=None),
            get_or_create_provisioned=AsyncMock(
                return_value=SimpleNamespace(id=uuid4())
            ),
            get_details=AsyncMock(
                return_value=SimpleNamespace(subscription=None, plan=None)
            ),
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

    await service.provision_business(
        onboarding_id,
        "telegram-token",
        bot_tg_id=456,
    )

    sent_business = backend.create_business.await_args.args[0]
    assert sent_business.working_hours_start == "09:00"
    assert sent_business.working_hours_end == "21:00"
    assert sent_business.weekend_days == [5, 6]
    assert sent_business.onboarding_id == onboarding_id
