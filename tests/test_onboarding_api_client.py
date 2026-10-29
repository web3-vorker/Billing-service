from uuid import uuid4

import aiohttp
import pytest

from bot.utils.onboarding_api import OnboardingAPI, OnboardingAPIError


class FakeResponse:
    def __init__(self, *, status: int = 200, payload=None, json_error=None) -> None:
        self.status = status
        self.payload = payload if payload is not None else {}
        self.json_error = json_error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def json(self):
        if self.json_error:
            raise self.json_error
        return self.payload


class FakeClientSession:
    response = FakeResponse(payload={"id": "session-id"})
    request_args = None
    request_error = None

    def __init__(self, **_kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def request(self, *args, **kwargs):
        type(self).request_args = (args, kwargs)
        if type(self).request_error:
            raise type(self).request_error
        return type(self).response


@pytest.mark.asyncio
async def test_create_session_sends_endpoint_headers_and_complete_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.response = FakeResponse(payload={"id": "session-id"})
    FakeClientSession.request_args = None
    FakeClientSession.request_error = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test/", api_key="test-key")

    response = await api.create_session(
        owner_tg_id=123,
        business_name="Test business",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[5, 6],
        plan="Pro",
    )

    assert response == {"id": "session-id"}
    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == ("POST", "http://onboarding.test/internal/onboarding/sessions")
    assert kwargs["headers"] == {
        "X-Billing-Service-Key": "test-key",
        "X-TG-ID": "123",
    }
    assert kwargs["json"] == {
        "owner_tg_id": 123,
        "business_name": "Test business",
        "working_hours_start": "09:00",
        "working_hours_end": "18:00",
        "weekend_days": [5, 6],
        "plan": "Pro",
    }


@pytest.mark.asyncio
async def test_create_session_sends_available_telegram_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.response = FakeResponse(payload={"id": "session-id"})
    FakeClientSession.request_args = None
    FakeClientSession.request_error = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    await api.create_session(
        owner_tg_id=123,
        business_name="Test business",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[],
        plan="Pro",
        username="owner",
        first_name="Alex",
    )

    assert FakeClientSession.request_args is not None
    _, kwargs = FakeClientSession.request_args
    assert kwargs["json"]["username"] == "owner"
    assert kwargs["json"]["first_name"] == "Alex"
    assert "last_name" not in kwargs["json"]


@pytest.mark.asyncio
async def test_get_plans_uses_authenticated_plans_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "success": True,
        "plans": [{"id": "plan-id", "code": "starter"}],
    }
    FakeClientSession.response = FakeResponse(payload=payload)
    FakeClientSession.request_args = None
    FakeClientSession.request_error = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test/", api_key="test-key")

    response = await api.get_plans()

    assert response == payload
    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == ("GET", "http://onboarding.test/internal/onboarding/plans")
    assert kwargs["headers"] == {"X-Billing-Service-Key": "test-key"}


@pytest.mark.asyncio
async def test_provision_business_sends_token_and_session_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.response = FakeResponse(payload={"success": True})
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")
    onboarding_id = uuid4()

    await api.provision_business(
        onboarding_id,
        "bot-secret",
        owner_tg_id=123,
        bot_tg_id=456,
    )

    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "POST",
        f"http://onboarding.test/internal/onboarding/sessions/{onboarding_id}/provision",
    )
    assert kwargs["json"] == {"bot_token": "bot-secret", "bot_tg_id": 456}
    assert kwargs["headers"]["X-TG-ID"] == "123"


@pytest.mark.asyncio
async def test_get_or_create_user_sends_telegram_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.response = FakeResponse(payload={"telegram_id": 123})
    FakeClientSession.request_args = None
    FakeClientSession.request_error = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    user = await api.get_or_create_user(
        owner_tg_id=123,
        username="owner",
        first_name="Alex",
    )

    assert user == {"telegram_id": 123}
    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "POST",
        "http://onboarding.test/internal/onboarding/users",
    )
    assert kwargs["headers"] == {
        "X-Billing-Service-Key": "test-key",
        "X-TG-ID": "123",
    }
    assert kwargs["json"] == {
        "username": "owner",
        "first_name": "Alex",
    }


@pytest.mark.asyncio
async def test_list_business_accounts_uses_owner_scoped_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {"business_accounts": [{"id": "business-account-id"}]}
    FakeClientSession.response = FakeResponse(payload=payload)
    FakeClientSession.request_args = None
    FakeClientSession.request_error = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    response = await api.list_business_accounts(owner_tg_id=123)

    assert response == payload
    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "GET",
        "http://onboarding.test/internal/onboarding/business-accounts",
    )
    assert kwargs["headers"] == {
        "X-Billing-Service-Key": "test-key",
        "X-TG-ID": "123",
    }


@pytest.mark.asyncio
async def test_dashboard_summary_uses_owner_scoped_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "business_count": 2,
        "active_subscription_count": 1,
        "next_subscription_end": "2026-11-20T00:00:00Z",
    }
    FakeClientSession.response = FakeResponse(payload=payload)
    FakeClientSession.request_args = None
    FakeClientSession.request_error = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    result = await api.get_business_account_dashboard(owner_tg_id=123)

    assert result == payload
    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "GET",
        "http://onboarding.test/internal/onboarding/business-accounts/dashboard",
    )
    assert kwargs["headers"] == {
        "X-Billing-Service-Key": "test-key",
        "X-TG-ID": "123",
    }


@pytest.mark.asyncio
async def test_get_business_account_uses_owner_scoped_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.response = FakeResponse(payload={"business_account": {}})
    FakeClientSession.request_args = None
    FakeClientSession.request_error = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")
    account_id = uuid4()

    response = await api.get_business_account(account_id, owner_tg_id=123)

    assert response == {"business_account": {}}
    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "GET",
        f"http://onboarding.test/internal/onboarding/business-accounts/{account_id}",
    )
    assert kwargs["headers"] == {
        "X-Billing-Service-Key": "test-key",
        "X-TG-ID": "123",
    }


@pytest.mark.asyncio
async def test_get_business_account_payments_uses_owner_scoped_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    payload = {"payments": [{"status": "paid"}]}
    FakeClientSession.response = FakeResponse(payload=payload)
    FakeClientSession.request_args = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    response = await api.get_business_account_payments(
        account_id,
        owner_tg_id=123,
        offset=10,
        limit=5,
    )

    assert response == payload
    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "GET",
        "http://onboarding.test/internal/onboarding/business-accounts/payments",
    )
    assert kwargs["params"] == {
        "business_account_id": str(account_id),
        "offset": "10",
        "limit": "5",
    }
    assert kwargs["headers"] == {
        "X-Billing-Service-Key": "test-key",
        "X-TG-ID": "123",
    }


@pytest.mark.asyncio
async def test_renew_subscription_sends_owner_and_idempotency_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    FakeClientSession.response = FakeResponse(
        payload={"payment_response": {"status": "pending"}}
    )
    FakeClientSession.request_args = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    await api.renew_subscription(
        account_id,
        "https://t.me/onboarding_bot",
        owner_tg_id=123,
        idempotency_key="renewal-request-1",
    )

    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "POST",
        "http://onboarding.test/internal/onboarding/renew-subscription",
    )
    assert kwargs["params"] == {
        "business_account_id": str(account_id),
        "return_url": "https://t.me/onboarding_bot",
    }
    assert kwargs["headers"] == {
        "X-Billing-Service-Key": "test-key",
        "X-TG-ID": "123",
        "Idempotency-Key": "renewal-request-1",
    }


@pytest.mark.asyncio
async def test_retry_sends_return_url_as_query_parameter_and_session_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.response = FakeResponse(payload={"success": True})
    FakeClientSession.request_args = None
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")
    onboarding_id = uuid4()

    await api.retry(
        onboarding_id,
        "https://t.me/onboarding_bot",
        owner_tg_id=123,
    )

    assert FakeClientSession.request_args is not None
    args, kwargs = FakeClientSession.request_args
    assert args == (
        "POST",
        f"http://onboarding.test/internal/onboarding/sessions/{onboarding_id}/retry",
    )
    assert kwargs["params"] == {"return_url": "https://t.me/onboarding_bot"}
    assert kwargs["headers"]["X-TG-ID"] == "123"


@pytest.mark.asyncio
async def test_api_preserves_error_code_from_non_success_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.response = FakeResponse(
        status=409,
        payload={
            "error": "bot_already_registered",
            "message": "Telegram bot is already registered",
        },
    )
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    with pytest.raises(OnboardingAPIError) as exc_info:
        await api.get_session(uuid4(), owner_tg_id=123)

    assert exc_info.value.status == 409
    assert exc_info.value.error_code == "bot_already_registered"
    assert str(exc_info.value) == "Telegram bot is already registered"


@pytest.mark.asyncio
async def test_api_rejects_non_object_success_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.response = FakeResponse(payload=["unexpected"])
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    with pytest.raises(OnboardingAPIError, match="unexpected response"):
        await api.create_payment(uuid4(), "https://t.me/test", owner_tg_id=123)


@pytest.mark.asyncio
async def test_api_reports_connection_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClientSession.request_error = aiohttp.ClientConnectionError()
    monkeypatch.setattr(aiohttp, "ClientSession", FakeClientSession)
    api = OnboardingAPI(base_url="http://onboarding.test", api_key="test-key")

    with pytest.raises(OnboardingAPIError, match="Unable to reach"):
        await api.create_session(
            owner_tg_id=123,
            business_name="Test business",
            working_hours_start="09:00",
            working_hours_end="18:00",
            weekend_days=[],
            plan="Pro",
        )

    FakeClientSession.request_error = None
