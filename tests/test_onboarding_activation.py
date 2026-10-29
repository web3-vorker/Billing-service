from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.services.onboarding import OnboardingService
from app.schemas.gateway import ActivateBotRequest


@pytest.mark.asyncio
async def test_activate_forwards_numeric_telegram_bot_id_to_gateway() -> None:
    onboarding_id = uuid4()
    session = SimpleNamespace(
        business_id=42,
        bot_id=8250868508,
        plan="Pro",
    )
    repository = SimpleNamespace(
        update_status=AsyncMock(),
        get_by_id=AsyncMock(return_value=session),
        complete=AsyncMock(),
        fail=AsyncMock(),
        session=SimpleNamespace(commit=AsyncMock()),
    )
    backend = SimpleNamespace(activate_business=AsyncMock())
    gateway = SimpleNamespace(
        activate_bot=AsyncMock(return_value=SimpleNamespace(success=True, message="ok"))
    )
    backend_context = MagicMock()
    backend_context.__aenter__ = AsyncMock(return_value=backend)
    gateway_context = MagicMock()
    gateway_context.__aenter__ = AsyncMock(return_value=gateway)
    service = OnboardingService(
        repo=repository,  # type: ignore[arg-type]
        payment_service=None,  # type: ignore[arg-type]
        user_service=None,  # type: ignore[arg-type]
        business_account_service=None,  # type: ignore[arg-type]
        plan_service=SimpleNamespace(
            get_by_identifier=AsyncMock(
                return_value=SimpleNamespace(duration_days=30, name="Pro")
            )
        ),  # type: ignore[arg-type]
        session=None,  # type: ignore[arg-type]
        backend_client=backend_context,  # type: ignore[arg-type]
        gateway_client=gateway_context,  # type: ignore[arg-type]
        publisher=None,  # type: ignore[arg-type]
    )

    result = await service.activate(onboarding_id)

    activation_request = gateway.activate_bot.await_args.args[0]
    assert isinstance(activation_request, ActivateBotRequest)
    assert activation_request.bot_tg_id == 8250868508
    backend.activate_business.assert_awaited_once()
    repository.complete.assert_awaited_once_with(onboarding_id)
    assert result["ok"] is True
