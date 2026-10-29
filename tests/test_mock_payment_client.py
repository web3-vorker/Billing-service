from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from app.clients.payment.factory import get_payment_client
from app.clients.payment.http_mock import MockPaymentProviderClient
from app.clients.payment.mock import MockPaymentClient
from app.schemas.payment import PaymentCreate
from app.services.payment import PaymentService


@pytest.mark.asyncio
async def test_mock_payment_is_idempotent_and_status_can_be_changed() -> None:
    client = MockPaymentClient()
    charge_args = {
        "amount": Decimal("1499.00"),
        "currency": "RUB",
        "idempotency_key": "attempt-1",
        "return_url": "https://example.com/return",
        "metadata": {"payment_attempt_id": "attempt-1"},
    }

    first = await client.charge(**charge_args)
    duplicate = await client.charge(**charge_args)

    assert first.provider_payment_id == duplicate.provider_payment_id
    assert first.status == duplicate.status == "pending"
    assert first.confirmation_url == duplicate.confirmation_url
    assert first.confirmation_url.startswith("http://mock-payment.local/")

    client.set_payment_status(first.provider_payment_id, "paid")
    status = await client.get_payment_status(
        idempotency_key="attempt-1"
    )

    assert status.provider_payment_id == first.provider_payment_id
    assert status.status == "paid"
    assert status.paid is True
    assert status.amount == 1499.0
    assert status.currency == "RUB"
    assert status.confirmation_url is None


@pytest.mark.asyncio
async def test_payment_service_records_mock_as_payment_provider() -> None:
    onboarding_id = uuid4()
    attempt = SimpleNamespace(
        id=uuid4(),
        onboarding_id=onboarding_id,
        provider="mock",
        provider_payment_id=None,
        confirmation_url=None,
        amount=Decimal("1499.00"),
        currency="RUB",
        payment_type="initial",
        status="processing",
    )
    repository = SimpleNamespace(
        reserve_attempt=AsyncMock(return_value=attempt),
        session=SimpleNamespace(commit=AsyncMock()),
        update_provider_payment=AsyncMock(),
        mark_paid=AsyncMock(),
    )
    service = PaymentService(repository, MockPaymentClient())  # type: ignore[arg-type]

    response = await service.pay_subscription(
        onboarding_id=str(onboarding_id),
        amount=Decimal("1499.00"),
        return_url="https://example.com/return",
    )

    payment_create = repository.reserve_attempt.await_args.args[0]
    assert isinstance(payment_create, PaymentCreate)
    assert payment_create.provider == "mock"
    assert response.provider == "mock"
    assert response.status == "pending"


@pytest.mark.asyncio
async def test_mock_paid_status_passes_payment_webhook_verification() -> None:
    client = MockPaymentClient()
    charge = await client.charge(
        amount=Decimal("1499.00"),
        currency="RUB",
        idempotency_key="attempt-webhook",
        return_url="https://example.com/return",
    )
    client.set_payment_status(charge.provider_payment_id, "paid")
    local_payment = SimpleNamespace(
        provider_payment_id=charge.provider_payment_id,
        status="pending",
        amount=Decimal("1499.00"),
        currency="RUB",
    )
    repository = SimpleNamespace(
        get_by_provider_payment_id=AsyncMock(return_value=local_payment)
    )
    service = PaymentService(repository, client)  # type: ignore[arg-type]
    webhook_payment = SimpleNamespace(
        id=charge.provider_payment_id,
        status="succeeded",
        paid=True,
        amount=SimpleNamespace(value="1499.00", currency="RUB"),
    )

    assert await service.verify_payment_data(webhook_payment) is True


def test_mock_provider_requires_development_or_test_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.clients.payment import factory

    monkeypatch.setattr(factory, "_payment_client", None)
    monkeypatch.setattr(factory.config, "payment_provider", "mock")
    monkeypatch.setattr(factory.config, "app_env", "production")

    with pytest.raises(RuntimeError, match="only allowed"):
        get_payment_client()


def test_factory_returns_mock_client_in_test_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.clients.payment import factory

    monkeypatch.setattr(factory, "_payment_client", None)
    monkeypatch.setattr(factory.config, "payment_provider", "mock")
    monkeypatch.setattr(factory.config, "app_env", "test")
    monkeypatch.setattr(
        factory.config,
        "mock_payment_api_url",
        "http://mock-provider.test",
    )

    client = get_payment_client()

    assert isinstance(client, MockPaymentProviderClient)
    assert client.api_url == "http://mock-provider.test"
    assert get_payment_client() is client
