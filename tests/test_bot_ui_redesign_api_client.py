from uuid import uuid4

import aiohttp
import pytest

from bot.utils.onboarding_api import OnboardingAPI


class FakeResponse:
    status = 200

    def __init__(self, url: str) -> None:
        self.url = url

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def json(self):
        if self.url.endswith("/payment/cancel"):
            return {
                "provider_payment_id": "provider-payment-1",
                "status": "canceled",
                "cancelled": True,
            }
        return {
            "success": True,
            "onboarding_id": "session-id",
            "status": "CANCELED",
        }


class FakeClientSession:
    request_args = None

    def __init__(self, **_kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def request(self, *args, **kwargs):
        type(self).request_args = (args, kwargs)
        return FakeResponse(args[1])


@pytest.mark.asyncio
async def test_cancel_payment_sends_owner_header_and_optional_id_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.request_args = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")
    onboarding_id = uuid4()

    result = await api.cancel_payment(onboarding_id, owner_tg_id=123)

    assert result["cancelled"] is True
    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "POST",
        f"http://onboarding.test/internal/onboarding/sessions/{onboarding_id}/payment/cancel",
    )
    assert kwargs["json"] == {"provider_payment_id": None}
    assert kwargs["headers"] == {
        "X-Onboarding-Service-Key": "test-key",
        "X-TG-ID": "123",
    }


@pytest.mark.asyncio
async def test_cancel_session_sends_owner_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.request_args = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")
    onboarding_id = uuid4()

    result = await api.cancel_session(onboarding_id, owner_tg_id=123)

    assert result["status"] == "CANCELED"
    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "POST",
        f"http://onboarding.test/internal/onboarding/sessions/{onboarding_id}/cancel",
    )
    assert kwargs["headers"] == {
        "X-Onboarding-Service-Key": "test-key",
        "X-TG-ID": "123",
    }
