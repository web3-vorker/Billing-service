from decimal import Decimal
from datetime import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from app.clients.payment.http_mock import MockPaymentProviderClient
from app.config.onboarding_config import config
from app.models.base import Base
from app.models.business_accounts import BusinessAccount
from app.models.onboarding_sessions import OnboardingSession
from app.models.payments import Payment
from app.models.subscriptions import Subscription
from app.models.users import User
from app.mock_payment_provider import app as provider_app, store
from app.routers.internal.onboarding import get_onboarding_service
from app.routers.main import app as onboarding_app
from app.repositories.onboarding import OnboardingRepository
from app.repositories.business_account import BusinessAccountRepository
from app.repositories.plan import PlanRepository
from app.repositories.payment import PaymentRepository
from app.repositories.subscription import SubscriptionRepository
from app.repositories.user import UserRepository
from app.schemas.payment import YooKassaWebhook
from app.schemas.onboarding import OnboardingStatus
from app.schemas.plan import PlanCreate
from app.services.onboarding import OnboardingService
from app.services.business_account import BusinessAccountService
from app.services.payment import PaymentService
from app.services.plan import PlanService
from app.services.subscription import SubscriptionService
from app.services.user import UserService


@pytest.fixture(autouse=True)
def reset_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store._payments.clear()
    store._payments_by_idempotency_key.clear()
    monkeypatch.setattr(config, "app_env", "test")
    monkeypatch.setattr(config, "payment_provider", "mock")
    monkeypatch.setattr(
        config,
        "mock_provider_webhook_secret",
        "test-mock-provider-secret",
    )
    monkeypatch.setattr(
        config,
        "mock_payment_public_url",
        "http://localhost:8010",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "expected_event", "expected_status"),
    [
        ("succeeded", "payment.succeeded", "succeeded"),
        ("canceled", "payment.canceled", "canceled"),
    ],
)
async def test_checkout_action_sends_yookassa_webhook_and_redirects(
    outcome: str,
    expected_event: str,
    expected_status: str,
) -> None:
    webhook_calls: list[tuple[str, dict]] = []

    async def send_webhook(event: str, payload: dict) -> None:
        webhook_calls.append((event, payload))

    provider_app.state.webhook_sender = send_webhook
    transport = ASGITransport(app=provider_app)
    payment_client = MockPaymentProviderClient(
        api_url="http://provider.test",
        transport=transport,
    )
    payment = await payment_client.charge(
        amount=Decimal("1499.00"),
        currency="RUB",
        idempotency_key="payment-attempt-1",
        return_url="https://t.me/test_onboarding_bot",
        metadata={"onboarding_id": "session-1"},
    )
    assert payment.confirmation_url is not None
    existing_status = await payment_client.get_payment_status(
        payment_id=payment.provider_payment_id,
    )
    assert existing_status.confirmation_url == payment.confirmation_url

    async with AsyncClient(
        transport=transport,
        base_url="http://provider.test",
    ) as browser:
        checkout = await browser.get(urlsplit(payment.confirmation_url).path)
        action = await browser.post(
            f"/pay/{payment.provider_payment_id}/{outcome}",
            follow_redirects=False,
        )
        status = await browser.get(
            f"/api/payments/{payment.provider_payment_id}"
        )

    assert "Оплатить" in checkout.text
    assert "Отменить платёж" in checkout.text
    assert action.status_code == 303
    assert status.json()["status"] == (
        "paid" if expected_status == "succeeded" else "canceled"
    )
    location = urlsplit(action.headers["location"])
    assert location.scheme == "https"
    assert location.netloc == "t.me"
    assert parse_qs(location.query)["status"] == [
        "paid" if expected_status == "succeeded" else "canceled"
    ]

    assert len(webhook_calls) == 1
    event, payload = webhook_calls[0]
    assert event == expected_event
    parsed = YooKassaWebhook.model_validate(payload)
    payment_object = parsed.get_payment_object()
    assert payment_object is not None
    assert payment_object.id == payment.provider_payment_id
    assert payment_object.status == expected_status
    assert payment_object.test is True
    assert payment_object.amount.value == "1499.00"
    assert payment_object.amount.currency == "RUB"


@pytest.mark.asyncio
async def test_checkout_retries_webhook_delivery_for_same_finalized_payment() -> None:
    attempts = 0

    async def send_webhook(_event: str, _payload: dict) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("onboarding API temporarily unavailable")

    provider_app.state.webhook_sender = send_webhook
    transport = ASGITransport(app=provider_app)
    payment = await MockPaymentProviderClient(
        api_url="http://provider.test",
        transport=transport,
    ).charge(
        amount=Decimal("1499.00"),
        currency="RUB",
        idempotency_key="payment-attempt-retry",
        return_url="https://t.me/test_onboarding_bot",
    )

    async with AsyncClient(
        transport=transport,
        base_url="http://provider.test",
    ) as browser:
        failed_delivery = await browser.post(
            f"/pay/{payment.provider_payment_id}/succeeded",
        )
        retried_delivery = await browser.post(
            f"/pay/{payment.provider_payment_id}/succeeded",
            follow_redirects=False,
        )

    assert failed_delivery.status_code == 502
    assert "Повторить" in failed_delivery.text
    assert retried_delivery.status_code == 303
    assert attempts == 2


@pytest.mark.asyncio
async def test_duplicate_mock_webhook_is_idempotent_over_http(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'mock-payment-e2e.db'}"
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    onboarding_id = uuid4()
    async with session_factory() as session:
        user = User(telegram_id=123456789)
        session.add(user)
        await session.flush()
        account = BusinessAccount(
            owner_user_id=user.id,
            main_backend_business_id=42,
            gateway_bot_id=8250868508,
            bot_tg_id=8250868508,
            business_name="Test salon",
            status="active",
        )
        session.add(account)
        await session.flush()
        plan = await PlanRepository(session).create(
            PlanCreate(
                code="pro",
                name="Pro",
                price=Decimal("1499.00"),
                duration_days=30,
            )
        )
        session.add(
            OnboardingSession(
                id=onboarding_id,
                user_id=user.id,
                business_account_id=account.id,
                owner_tg_id=123456789,
                business_name="Test salon",
                working_hours_start=time(9),
                working_hours_end=time(18),
                weekend_days=[],
                plan="Pro",
                status=OnboardingStatus.WAITING_PAYMENT,
                business_id=42,
                bot_id=8250868508,
            )
        )
        await session.commit()

    payment_client = MockPaymentProviderClient(
        api_url="http://provider.test",
        transport=ASGITransport(app=provider_app),
    )
    backend = SimpleNamespace(activate_business=AsyncMock())
    gateway = SimpleNamespace(
        activate_bot=AsyncMock(return_value=SimpleNamespace(success=True, message="ok"))
    )
    publisher = SimpleNamespace(publish_payment_event=AsyncMock())
    webhook_deliveries = 0

    def context_manager(value):
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=value)
        context.__aexit__ = AsyncMock(return_value=False)
        return context

    async def get_service():
        async with session_factory() as session:
            subscription_repo = SubscriptionRepository(session)
            plan_repo = PlanRepository(session)
            yield OnboardingService(
                repo=OnboardingRepository(session),
                payment_service=PaymentService(
                    PaymentRepository(session),
                    payment_client,
                ),
                user_service=UserService(session, UserRepository(session)),
                business_account_service=BusinessAccountService(
                    BusinessAccountRepository(session),
                    subscription_repo,
                    plan_repo,
                ),
                subscription_service=SubscriptionService(subscription_repo),
                plan_service=PlanService(plan_repo),
                session=session,
                backend_client=context_manager(backend),
                gateway_client=context_manager(gateway),
                publisher=publisher,
            )

    async def deliver_webhook(_event: str, payload: dict) -> None:
        nonlocal webhook_deliveries
        async with AsyncClient(
            transport=ASGITransport(app=onboarding_app),
            base_url="http://onboarding.test",
        ) as client:
            for _ in range(2):
                response = await client.post(
                    "/webhooks/mock",
                    json=payload,
                    headers={
                        "X-Mock-Provider-Secret": config.mock_provider_webhook_secret,
                    },
                )
                response.raise_for_status()
                webhook_deliveries += 1

    provider_app.state.webhook_sender = deliver_webhook
    onboarding_app.dependency_overrides[get_onboarding_service] = get_service
    monkeypatch.setattr(
        "app.routers.webhook.yookassa.get_payment_client",
        lambda: payment_client,
    )

    try:
        async with session_factory() as session:
            subscription_repo = SubscriptionRepository(session)
            plan_repo = PlanRepository(session)
            service = OnboardingService(
                repo=OnboardingRepository(session),
                payment_service=PaymentService(
                    PaymentRepository(session),
                    payment_client,
                ),
                user_service=UserService(session, UserRepository(session)),
                business_account_service=BusinessAccountService(
                    BusinessAccountRepository(session),
                    subscription_repo,
                    plan_repo,
                ),
                subscription_service=SubscriptionService(subscription_repo),
                plan_service=PlanService(plan_repo),
                session=session,
                backend_client=context_manager(backend),
                gateway_client=context_manager(gateway),
                publisher=publisher,
            )
            payment = await service.create_payment(
                onboarding_id,
                "https://t.me/test_onboarding_bot",
            )

        assert payment.confirmation_url is not None
        payment_id = payment.provider_payment_id
        assert payment_id is not None
        async with AsyncClient(
            transport=ASGITransport(app=provider_app),
            base_url="http://provider.test",
        ) as browser:
            result = await browser.post(
                f"/pay/{payment_id}/succeeded",
                follow_redirects=False,
            )

        assert result.status_code == 303
        async with session_factory() as session:
            onboarding = await session.get(OnboardingSession, onboarding_id)
            stored_payment = await session.scalar(
                select(Payment).where(
                    Payment.provider_payment_id == payment_id
                )
            )
            subscription = await session.scalar(
                select(Subscription).where(
                    Subscription.onboarding_id == onboarding_id
                )
            )
        assert onboarding is not None
        assert onboarding.status == OnboardingStatus.COMPLETED
        assert stored_payment is not None
        assert stored_payment.status == "paid"
        assert subscription is not None
        assert subscription.plan_id == plan.id
        assert stored_payment.subscription_id == subscription.id
        assert webhook_deliveries == 2
        backend.activate_business.assert_awaited_once()
        gateway.activate_bot.assert_awaited_once()
        publisher.publish_payment_event.assert_awaited_once()
    finally:
        onboarding_app.dependency_overrides.pop(get_onboarding_service, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_mock_webhook_endpoint_requires_shared_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "mock_provider_webhook_secret", "expected-secret")
    onboarding_app.dependency_overrides[get_onboarding_service] = lambda: object()

    try:
        async with AsyncClient(
            transport=ASGITransport(app=onboarding_app),
            base_url="http://onboarding.test",
        ) as client:
            response = await client.post(
                "/webhooks/mock",
                headers={"X-Mock-Provider-Secret": "wrong-secret"},
                json={
                    "type": "notification",
                    "event": "payment.succeeded",
                    "object": {
                        "id": "payment-1",
                        "status": "succeeded",
                        "amount": {"value": "1499.00", "currency": "RUB"},
                        "created_at": "2026-10-03T10:00:00Z",
                        "test": True,
                        "paid": True,
                        "refundable": False,
                    },
                },
            )
    finally:
        onboarding_app.dependency_overrides.pop(get_onboarding_service, None)

    assert response.status_code == 401


def test_mock_provider_disallows_production_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "app_env", "production")

    with pytest.raises(RuntimeError, match="only available"):
        from app.mock_payment_provider import _require_mock_environment

        _require_mock_environment()
