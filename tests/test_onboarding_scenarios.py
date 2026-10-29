from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.clients.payment.mock import MockPaymentClient
from app.exceptions.custom_exceptions import (
    BusinessActivationError,
    BotActivationError,
    BotAlreadyRegisteredError,
    ActiveSubscriptionPlanConflictError,
    GatewayServiceError,
    InvalidOnboardingStatusError,
    OnboardingOwnershipError,
    PaymentIdempotencyConflictError,
)
from app.models.base import Base
from app.models.onboarding_sessions import OnboardingSession
from app.models.outbox_events import OutboxEvent
from app.models.payments import Payment
from app.models.subscriptions import Subscription
from app.models.subscription_events import SubscriptionEvent
from app.repositories.onboarding import OnboardingRepository
from app.repositories.business_account import BusinessAccountRepository
from app.repositories.plan import PlanRepository
from app.repositories.payment import PaymentRepository
from app.repositories.subscription import SubscriptionRepository
from app.repositories.user import UserRepository
from app.schemas.business_account import BusinessAccountResponse
from app.schemas.payment import PaymentCreate, PaymentRecordResponse
from app.schemas.onboarding import OnboardingSessionUpdate, OnboardingStatus
from app.schemas.plan import PlanCreate
from app.services.onboarding import OnboardingService
from app.services.business_account import BusinessAccountService
from app.services.payment import PaymentService
from app.services.plan import PlanService
from app.services.subscription import SubscriptionService
from app.services.user import UserService
from app.schemas.payment import YooKassaWebhook
from app.routers.webhook.yookassa import _process_payment_webhook


class AsyncContext:
    def __init__(self, value: object) -> None:
        self.value = value

    async def __aenter__(self) -> object:
        return self.value

    async def __aexit__(self, *_args: object) -> None:
        return None


class FakeBackend:
    def __init__(self) -> None:
        self.businesses: dict[UUID, int] = {}
        self.create_requests = []
        self.create_calls = 0
        self.activation_failure_once = False
        self.activation_calls = _AsyncCall()
        self.business_is_active = False

    async def create_business(self, request) -> SimpleNamespace:
        self.create_calls += 1
        self.create_requests.append(request)
        business_id = self.businesses.setdefault(request.onboarding_id, 401)
        return SimpleNamespace(business_id=business_id, api_key="business-api-key")

    async def activate_business(self, request) -> None:
        self.activation_calls.calls.append(((request,), {}))
        if self.activation_failure_once:
            self.activation_failure_once = False
            raise httpx.ConnectError("temporary backend outage")
        self.business_is_active = True

    async def get_business_status(self, _business_id: int) -> SimpleNamespace:
        return SimpleNamespace(
            status="active" if self.business_is_active else "pending"
        )


class FakeGateway:
    def __init__(self) -> None:
        self.bots: dict[str, int] = {}
        self.register_calls = 0
        self.register_failure_once = False
        self.activate_bot = _AsyncCall(
            return_value=SimpleNamespace(success=True, message="ok")
        )

    async def register_bot(self, request) -> SimpleNamespace:
        self.register_calls += 1
        bot_id = self.bots.setdefault(request.bot_token, 8250868508)
        if self.register_failure_once:
            self.register_failure_once = False
            raise httpx.ReadTimeout("response lost after registration")
        return SimpleNamespace(
            bot_tg_id=bot_id,
            bot_username="appointme_connect_bot",
        )


class _AsyncCall:
    def __init__(self, return_value=None) -> None:
        self.calls: list[tuple[tuple, dict]] = []
        self.return_value = return_value

    async def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.return_value


class FakePublisher:
    def __init__(self) -> None:
        self.events: list[dict] = []

    async def publish_payment_event(self, **event: object) -> None:
        self.events.append(event)

    async def publish_activation_failure_event(self, **event: object) -> None:
        self.events.append(
            {
                "event": "onboarding.activation_failed",
                **event,
            }
        )


@pytest_asyncio.fixture
async def onboarding_harness(
    tmp_path,
) -> AsyncIterator[SimpleNamespace]:
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'onboarding-scenarios.db'}"
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    backend = FakeBackend()
    gateway = FakeGateway()
    publisher = FakePublisher()
    payment_client = MockPaymentClient()

    async with session_factory() as session:
        payment_repo = PaymentRepository(session)
        subscription_repo = SubscriptionRepository(session)
        plan_repo = PlanRepository(session)
        service = OnboardingService(
            repo=OnboardingRepository(session),
            payment_service=PaymentService(payment_repo, payment_client),
            user_service=UserService(session, UserRepository(session)),
            business_account_service=BusinessAccountService(
                BusinessAccountRepository(session),
                subscription_repo,
                plan_repo,
            ),
            subscription_service=SubscriptionService(subscription_repo),
            plan_service=PlanService(plan_repo),
            session=session,
            backend_client=AsyncContext(backend),  # type: ignore[arg-type]
            gateway_client=AsyncContext(gateway),  # type: ignore[arg-type]
            publisher=publisher,  # type: ignore[arg-type]
        )
        yield SimpleNamespace(
            service=service,
            session=session,
            session_factory=session_factory,
            backend=backend,
            gateway=gateway,
            publisher=publisher,
            payment_client=payment_client,
        )

    await engine.dispose()


async def provision(harness: SimpleNamespace) -> UUID:
    await ensure_pro_plan(harness)
    onboarding = await harness.service.create_session(
        owner_tg_id=123456789,
        business_name="Test Salon",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[5, 6],
        plan="pro",
    )
    await harness.service.provision_business(
        onboarding.id,
        "test-bot-token",
        bot_tg_id=8250868508,
    )
    return onboarding.id


@pytest.mark.asyncio
async def test_renewal_creates_separate_payment_and_extends_existing_subscription_once(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    initial_provider_payment_id = await create_pending_payment(
        harness,
        onboarding_id,
    )
    harness.payment_client.set_payment_status(
        initial_provider_payment_id,
        "paid",
    )
    await harness.service.handle_payment_success(initial_provider_payment_id)

    session = await harness.service.repo.get_by_id(onboarding_id)
    assert session is not None
    assert session.business_account_id is not None
    account = await harness.service.business_account_service.get_owned(
        session.business_account_id,
        session.user_id,
    )
    assert account is not None
    subscription = await harness.service.subscription_service.get_active_for_business(
        account.id
    )
    assert subscription is not None
    initial_period_end = subscription.current_period_end
    assert initial_period_end is not None

    with pytest.raises(OnboardingOwnershipError):
        await harness.service.renew_subscription(
            business_account_id=account.id,
            owner_user_id=uuid4(),
            return_url="https://example.com/return",
            idempotency_key="foreign-renewal-request",
        )

    idempotency_key = "renewal-test-request-1"
    renewal_payment = await harness.service.renew_subscription(
        business_account_id=account.id,
        owner_user_id=session.user_id,
        return_url="https://example.com/return",
        idempotency_key=idempotency_key,
    )
    same_request_payment = await harness.service.renew_subscription(
        business_account_id=account.id,
        owner_user_id=session.user_id,
        return_url="https://example.com/return",
        idempotency_key=idempotency_key,
    )

    assert renewal_payment.provider_payment_id != initial_provider_payment_id
    assert renewal_payment.id is not None
    assert renewal_payment.onboarding_id is None
    assert renewal_payment.subscription_id == subscription.id
    assert renewal_payment.business_account_id == account.id
    assert renewal_payment.payment_type == "renewal"
    assert renewal_payment.status == "pending"
    assert renewal_payment.amount == Decimal("1499.00")
    assert renewal_payment.currency == "RUB"
    assert same_request_payment.id == renewal_payment.id
    assert same_request_payment.provider_payment_id == (
        renewal_payment.provider_payment_id
    )
    with pytest.raises(PaymentIdempotencyConflictError):
        await harness.service.payment_service.payment_repo.reserve_attempt(
            PaymentCreate(
                business_account_id=account.id,
                subscription_id=subscription.id,
                payment_type="renewal",
                idempotency_key=idempotency_key,
                amount=Decimal("1.00"),
                currency="RUB",
            )
        )
    assert session.status == OnboardingStatus.COMPLETED
    assert len(harness.backend.activation_calls.calls) == 1
    activation_request = harness.backend.activation_calls.calls[0][0][0]
    assert activation_request.subscription_plan == "Pro"
    assert len(harness.gateway.activate_bot.calls) == 1

    provider_payment_id = renewal_payment.provider_payment_id
    assert provider_payment_id is not None
    harness.payment_client.set_payment_status(provider_payment_id, "paid")
    await harness.service.handle_payment_success(provider_payment_id)
    await harness.service.handle_payment_success(provider_payment_id)

    renewal_events = [
        event
        for event in harness.publisher.events
        if event.get("type") == "renewal"
    ]
    assert renewal_events
    assert renewal_events[-1]["status"] == "success"
    assert renewal_events[-1]["onboarding_id"] is None
    assert renewal_events[-1]["owner_tg_id"] == 123456789
    assert renewal_events[-1]["payment_id"] == provider_payment_id

    renewed_subscription = await harness.service.subscription_service.get_by_id(
        subscription.id
    )
    assert renewed_subscription is not None
    assert renewed_subscription.status == "active"
    assert renewed_subscription.current_period_end is not None
    expected_start = max(
        datetime.now(timezone.utc),
        initial_period_end.replace(tzinfo=timezone.utc)
        if initial_period_end.tzinfo is None
        else initial_period_end,
    )
    actual_period_end = renewed_subscription.current_period_end
    if actual_period_end.tzinfo is None:
        actual_period_end = actual_period_end.replace(tzinfo=timezone.utc)
    assert abs(
        (
            actual_period_end
            - (expected_start + timedelta(days=30))
        ).total_seconds()
    ) < 2
    assert await harness.session.scalar(
        select(func.count())
        .select_from(SubscriptionEvent)
        .where(SubscriptionEvent.payment_id == renewal_payment.id)
    ) == 1
    assert await harness.session.scalar(
        select(func.count())
        .select_from(Payment)
        .where(Payment.business_account_id == account.id)
    ) == 2
    assert len(harness.backend.activation_calls.calls) == 3
    assert len(harness.gateway.activate_bot.calls) == 3

    second_activation_request = harness.backend.activation_calls.calls[-1][0][0]
    assert second_activation_request.business_id == account.main_backend_business_id
    assert second_activation_request.subscription_expires_at is not None
    renewal_event = await harness.service.subscription_service.repository.get_renewal_event(
        renewal_payment.id
    )
    assert renewal_event is not None
    assert second_activation_request.subscription_expires_at.replace(
        tzinfo=timezone.utc
    ) == renewal_event.period_end.replace(tzinfo=timezone.utc)
    previous_activation_request = harness.backend.activation_calls.calls[-2][0][0]
    assert previous_activation_request.subscription_expires_at == (
        second_activation_request.subscription_expires_at.replace(
            tzinfo=timezone.utc
        )
    )
    completed_session = await harness.service.repo.get_by_id(onboarding_id)
    assert completed_session is not None
    assert completed_session.status == OnboardingStatus.COMPLETED

    next_renewal = await harness.service.renew_subscription(
        business_account_id=account.id,
        owner_user_id=session.user_id,
        return_url="https://example.com/return",
        idempotency_key="renewal-test-request-2",
    )
    assert next_renewal.id != renewal_payment.id
    assert next_renewal.provider_payment_id != renewal_payment.provider_payment_id


@pytest.mark.asyncio
async def test_renewal_retries_gateway_sync_without_extending_subscription_twice(
    onboarding_harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    initial_payment_id = await create_pending_payment(harness, onboarding_id)
    harness.payment_client.set_payment_status(initial_payment_id, "paid")
    await harness.service.handle_payment_success(initial_payment_id)

    onboarding = await harness.service.repo.get_by_id(onboarding_id)
    assert onboarding is not None
    assert onboarding.business_account_id is not None
    subscription = await harness.service.subscription_service.get_active_for_business(
        onboarding.business_account_id
    )
    assert subscription is not None

    renewal = await harness.service.renew_subscription(
        business_account_id=onboarding.business_account_id,
        owner_user_id=onboarding.user_id,
        return_url="https://example.com/return",
        idempotency_key="renewal-retry-test",
    )
    assert renewal.id is not None
    assert renewal.provider_payment_id is not None
    harness.payment_client.set_payment_status(renewal.provider_payment_id, "paid")

    activation_attempts = 0

    async def activate_bot_once_fails(_request) -> SimpleNamespace:
        nonlocal activation_attempts
        activation_attempts += 1
        if activation_attempts == 1:
            return SimpleNamespace(success=False, message="Temporary Gateway failure")
        return SimpleNamespace(success=True, message="ok")

    harness.gateway.activate_bot = activate_bot_once_fails
    monkeypatch.setattr(
        PaymentService,
        "verify_payment_data",
        _AsyncCall(return_value=True),
    )
    webhook = YooKassaWebhook(
        type="notification",
        event="payment.succeeded",
        object={
            "id": renewal.provider_payment_id,
            "status": "succeeded",
            "amount": {"value": "1499.00", "currency": "RUB"},
            "created_at": "2026-10-04T00:00:00Z",
            "test": True,
            "paid": True,
            "refundable": True,
        },
    )
    with pytest.raises(BotActivationError):
        await _process_payment_webhook(webhook, harness.service)

    after_failed_sync = await harness.service.subscription_service.get_by_id(
        subscription.id
    )
    assert after_failed_sync is not None
    first_renewed_period_end = after_failed_sync.current_period_end

    await _process_payment_webhook(webhook, harness.service)

    after_retry = await harness.service.subscription_service.get_by_id(
        subscription.id
    )
    assert after_retry is not None
    assert after_retry.current_period_end == first_renewed_period_end
    assert activation_attempts == 2
    assert len(harness.backend.activation_calls.calls) == 3
    assert await harness.session.scalar(
        select(func.count())
        .select_from(SubscriptionEvent)
        .where(SubscriptionEvent.payment_id == renewal.id)
    ) == 1


@pytest.mark.asyncio
async def test_immediately_paid_renewal_applies_payment_and_period_in_one_commit(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    initial_payment_id = await create_pending_payment(harness, onboarding_id)
    harness.payment_client.set_payment_status(initial_payment_id, "paid")
    await harness.service.handle_payment_success(initial_payment_id)

    onboarding = await harness.service.repo.get_by_id(onboarding_id)
    assert onboarding is not None
    assert onboarding.business_account_id is not None
    subscription = await harness.service.subscription_service.get_active_for_business(
        onboarding.business_account_id
    )
    assert subscription is not None
    current_end = subscription.current_period_end
    assert current_end is not None

    harness.payment_client.initial_status = "paid"
    renewal = await harness.service.renew_subscription(
        business_account_id=onboarding.business_account_id,
        owner_user_id=onboarding.user_id,
        return_url="https://example.com/return",
        idempotency_key="immediately-paid-renewal",
    )

    assert renewal.status == "paid"
    assert renewal.id is not None
    persisted_payment = await harness.service.payment_service.payment_repo.get_by_idempotency_key(
        "immediately-paid-renewal"
    )
    assert persisted_payment is not None
    assert persisted_payment.status == "paid"
    assert persisted_payment.paid_at is not None
    event = await harness.service.subscription_service.repository.get_renewal_event(
        persisted_payment.id
    )
    assert event is not None
    updated_subscription = await harness.service.subscription_service.get_by_id(
        subscription.id
    )
    assert updated_subscription is not None
    updated_end = updated_subscription.current_period_end
    if updated_end is not None and updated_end.tzinfo is None:
        updated_end = updated_end.replace(tzinfo=timezone.utc)
    normalized_current_end = (
        current_end.replace(tzinfo=timezone.utc)
        if current_end.tzinfo is None
        else current_end
    )
    assert updated_end is not None
    normalized_event_end = (
        event.period_end.replace(tzinfo=timezone.utc)
        if event.period_end.tzinfo is None
        else event.period_end
    )
    assert updated_end == normalized_event_end
    assert updated_end > normalized_current_end


@pytest.mark.asyncio
async def test_create_session_saves_and_reuses_telegram_user(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    first = await harness.service.create_session(
        owner_tg_id=123456789,
        business_name="First studio",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[],
        plan="Pro",
        username="owner",
        first_name="Alex",
    )
    user = await harness.service.get_user(123456789)

    assert user is not None
    assert first.user_id == user.id
    assert user.username == "owner"
    assert user.first_name == "Alex"
    assert user.last_seen_at is not None

    second = await harness.service.create_session(
        owner_tg_id=123456789,
        business_name="Second studio",
        working_hours_start="10:00",
        working_hours_end="19:00",
        weekend_days=[],
        plan="Base",
        username="owner_new",
        first_name="Alexandra",
    )
    assert second.user_id == first.user_id
    updated_user = await harness.service.get_user(123456789)
    assert updated_user is not None
    assert updated_user.username == "owner_new"


@pytest.mark.asyncio
async def test_provision_creates_and_reuses_owned_business_account(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    session = await harness.service.repo.get_by_id(onboarding_id)
    assert session is not None
    assert session.business_account_id is not None

    account = await harness.service.business_account_service.get_owned(
        session.business_account_id,
        session.user_id,
    )
    assert account is not None
    assert account.main_backend_business_id == 401
    assert account.gateway_bot_id == 8250868508
    assert account.bot_tg_id == 8250868508
    assert account.bot_username == "appointme_connect_bot"
    assert BusinessAccountResponse.model_validate(account).owner_user_id == session.user_id
    assert harness.backend.create_requests[0].subscription_plan == "Pro"

    await harness.service.provision_business(
        onboarding_id,
        "test-bot-token",
        bot_tg_id=8250868508,
    )
    assert harness.backend.create_calls == 1
    assert harness.gateway.register_calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("subscription_status", ["active", "expired", "canceled", "pending"])
async def test_provision_rejects_bot_linked_to_any_existing_subscription_before_side_effects(
    onboarding_harness: SimpleNamespace,
    subscription_status: str,
) -> None:
    harness = onboarding_harness
    original_onboarding_id = await provision(harness)
    original_session = await harness.service.repo.get_by_id(original_onboarding_id)
    assert original_session is not None
    assert original_session.business_account_id is not None
    account = await harness.service.business_account_service.get_owned(
        original_session.business_account_id,
        original_session.user_id,
    )
    assert account is not None
    subscription = await harness.service.subscription_service.create(
        account.id,
        (await ensure_pro_plan(harness)).id,
    )
    await harness.service.subscription_service.update_status(
        subscription.id,
        subscription_status,
    )
    await harness.session.commit()

    new_onboarding = await harness.service.create_session(
        owner_tg_id=987654321,
        business_name="Another salon",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[],
        plan="pro",
    )
    backend_calls_before = harness.backend.create_calls
    gateway_calls_before = harness.gateway.register_calls

    with pytest.raises(BotAlreadyRegisteredError):
        await harness.service.provision_business(
            new_onboarding.id,
            "another-bot-token",
            bot_tg_id=account.bot_tg_id,
        )

    unchanged_session = await harness.service.repo.get_by_id(new_onboarding.id)
    assert unchanged_session is not None
    assert unchanged_session.business_id is None
    assert unchanged_session.bot_id is None
    assert harness.backend.create_calls == backend_calls_before
    assert harness.gateway.register_calls == gateway_calls_before


async def create_active_subscription_for_account(
    harness: SimpleNamespace,
    account_id: UUID,
) -> None:
    plan = await ensure_pro_plan(harness)
    subscription = await harness.service.business_account_service.subscription_repository.create(
        account_id,
        plan.id,
    )
    now = datetime.now(timezone.utc)
    await harness.service.business_account_service.subscription_repository.set_period(
        subscription.id,
        now,
        now + timedelta(days=30),
    )
    await harness.session.commit()


@pytest.mark.asyncio
async def test_provision_rejects_plan_different_from_active_subscription(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    first_onboarding_id = await provision(harness)
    first_session = await harness.service.repo.get_by_id(first_onboarding_id)
    assert first_session is not None
    assert first_session.business_account_id is not None
    await create_active_subscription_for_account(
        harness,
        first_session.business_account_id,
    )

    new_onboarding = await harness.service.create_session(
        owner_tg_id=123456789,
        business_name="Another salon",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[],
        plan="base",
    )
    await harness.service.plan_service.create(
        PlanCreate(
            code="base",
            name="Base",
            price=Decimal("0"),
            duration_days=30,
        )
    )
    await harness.service.repo.update(
        new_onboarding.id,
        OnboardingSessionUpdate(
            business_account_id=first_session.business_account_id,
            business_id=first_session.business_id,
            bot_id=first_session.bot_id,
        ),
    )
    await harness.session.commit()
    with pytest.raises(
        ActiveSubscriptionPlanConflictError,
        match="уже активна подписка «Pro»",
    ):
        await harness.service.provision_business(
            new_onboarding.id,
            "another-bot-token",
            bot_tg_id=first_session.bot_id,
        )

    failed_session = await harness.service.repo.get_by_id(new_onboarding.id)
    assert failed_session is not None
    assert failed_session.status == OnboardingStatus.CREATED
    assert failed_session.business_account_id == first_session.business_account_id
    backend_create_calls = harness.backend.create_calls
    gateway_register_calls = harness.gateway.register_calls

    with pytest.raises(ActiveSubscriptionPlanConflictError):
        await harness.service.provision_business(
            new_onboarding.id,
            "another-bot-token",
            bot_tg_id=first_session.bot_id,
        )

    assert harness.backend.create_calls == backend_create_calls
    assert harness.gateway.register_calls == gateway_register_calls


@pytest.mark.asyncio
async def test_provision_allows_same_plan_as_active_subscription(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    first_onboarding_id = await provision(harness)
    first_session = await harness.service.repo.get_by_id(first_onboarding_id)
    assert first_session is not None
    assert first_session.business_account_id is not None
    await create_active_subscription_for_account(
        harness,
        first_session.business_account_id,
    )

    new_onboarding = await harness.service.create_session(
        owner_tg_id=123456789,
        business_name="Another salon",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[],
        plan="pro",
    )
    await harness.service.repo.update(
        new_onboarding.id,
        OnboardingSessionUpdate(
            business_account_id=first_session.business_account_id,
            business_id=first_session.business_id,
            bot_id=first_session.bot_id,
        ),
    )
    await harness.session.commit()
    await harness.service.provision_business(
        new_onboarding.id,
        "another-bot-token",
        bot_tg_id=first_session.bot_id,
    )

    provisioned_session = await harness.service.repo.get_by_id(new_onboarding.id)
    assert provisioned_session is not None
    assert provisioned_session.status == OnboardingStatus.CREATED
    assert provisioned_session.business_account_id == first_session.business_account_id


@pytest.mark.asyncio
async def test_payment_record_schema_reads_updated_payment_model(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    provider_payment_id = await create_pending_payment(harness, onboarding_id)
    payment = await harness.service.payment_service.payment_repo.get_by_provider_payment_id(
        provider_payment_id
    )

    assert payment is not None
    response = PaymentRecordResponse.model_validate(payment)
    assert response.onboarding_id == onboarding_id
    assert response.payment_type == "initial"
    assert response.amount == Decimal("1499.00")


async def create_pending_payment(
    harness: SimpleNamespace,
    onboarding_id: UUID,
) -> str:
    await ensure_pro_plan(harness)
    response = await harness.service.create_payment(
        onboarding_id,
        return_url="https://example.test/return",
    )
    assert response.status == "pending"
    assert response.provider_payment_id is not None
    return response.provider_payment_id


async def ensure_pro_plan(harness: SimpleNamespace):
    plan = await harness.service.plan_service.get_by_identifier("pro")
    if plan is None:
        plan = await harness.service.plan_service.create(
            PlanCreate(
                code="pro",
                name="Pro",
                price=Decimal("1499.00"),
                duration_days=30,
            )
        )
    return plan


@pytest.mark.asyncio
async def test_initial_payment_uses_plan_price_and_currency_from_database(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    plan = await ensure_pro_plan(harness)
    plan.price = Decimal("2475.50")
    plan.currency = "USD"
    await harness.session.commit()

    onboarding_id = await provision(harness)
    payment_response = await harness.service.create_payment(
        onboarding_id,
        return_url="https://example.test/return",
    )
    payment = await harness.session.get(Payment, payment_response.id)

    assert payment is not None
    assert payment.amount == Decimal("2475.50")
    assert payment.currency == "USD"
    onboarding = await harness.service.repo.get_by_id(onboarding_id)
    assert onboarding is not None
    assert payment.user_id == onboarding.user_id


@pytest.mark.asyncio
async def test_free_plan_activates_business_and_creates_active_subscription(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    plan = await harness.service.plan_service.create(
        PlanCreate(
            code="base",
            name="Base",
            price=Decimal("0"),
            currency="RUB",
            duration_days=30,
        )
    )
    onboarding = await harness.service.create_session(
        owner_tg_id=123456789,
        business_name="Free Salon",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[5, 6],
        plan="base",
    )
    await harness.service.provision_business(
        onboarding.id,
        "free-bot-token",
        bot_tg_id=8250868508,
    )

    response = await harness.service.create_payment(
        onboarding.id,
        return_url="https://example.test/return",
    )

    subscription = await harness.service.subscription_service.get_by_onboarding_id(
        onboarding.id
    )
    assert response.provider == "free"
    assert response.status == "paid"
    assert response.amount == Decimal("0")
    assert subscription is not None
    assert subscription.plan_id == plan.id
    assert subscription.status == "active"
    assert subscription.current_period_start is not None
    assert subscription.current_period_end is not None
    assert subscription.current_period_end - subscription.current_period_start == (
        timedelta(days=30)
    )
    assert len(harness.backend.activation_calls.calls) == 1
    activation_request = harness.backend.activation_calls.calls[0][0][0]
    assert activation_request.subscription_expires_at == (
        subscription.current_period_end.replace(tzinfo=timezone.utc)
        if subscription.current_period_end.tzinfo is None
        else subscription.current_period_end
    )

    await harness.service.create_payment(
        onboarding.id,
        return_url="https://example.test/return",
    )
    repeated_subscription = (
        await harness.service.subscription_service.get_by_onboarding_id(onboarding.id)
    )
    assert repeated_subscription is not None
    assert repeated_subscription.id == subscription.id
    assert repeated_subscription.current_period_end == subscription.current_period_end


@pytest.mark.asyncio
async def test_subscription_creation_recovers_from_unique_onboarding_race(
    onboarding_harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    onboarding = await harness.service.repo.get_by_id(onboarding_id)
    assert onboarding is not None
    assert onboarding.business_account_id is not None
    plan = await ensure_pro_plan(harness)
    subscription = await harness.service.subscription_service.create(
        business_account_id=onboarding.business_account_id,
        plan_id=plan.id,
        onboarding_id=onboarding_id,
    )
    period_start = datetime.now(timezone.utc)
    await harness.service.subscription_service.set_period(
        subscription.id,
        period_start,
        period_start + timedelta(days=30),
    )
    await harness.session.commit()

    find_subscription = AsyncMock(side_effect=[None, subscription])
    create_subscription = AsyncMock(
        side_effect=IntegrityError(
            "INSERT INTO subscriptions",
            {},
            Exception("UNIQUE constraint failed: subscriptions.onboarding_id"),
        )
    )
    monkeypatch.setattr(
        harness.service.subscription_service,
        "get_by_onboarding_id",
        find_subscription,
    )
    monkeypatch.setattr(
        harness.service.subscription_service,
        "create",
        create_subscription,
    )

    result = await harness.service.ensure_onboarding_subscription(
        onboarding_id=onboarding_id,
        business_account_id=onboarding.business_account_id,
        plan_id=plan.id,
        period_start=datetime.now(timezone.utc),
        period_end=datetime.now(timezone.utc) + timedelta(days=30),
    )

    assert result.id == subscription.id
    assert find_subscription.await_count == 2
    assert harness.session.is_active


@pytest.mark.asyncio
async def test_payment_success_activates_resources_and_duplicate_event_is_idempotent(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    provider_payment_id = await create_pending_payment(harness, onboarding_id)
    harness.payment_client.set_payment_status(provider_payment_id, "paid")

    await harness.service.handle_payment_success(provider_payment_id)
    await harness.service.handle_payment_success(provider_payment_id)

    onboarding = await harness.session.get(OnboardingSession, onboarding_id)
    payment = await harness.session.scalar(
        select(Payment).where(Payment.provider_payment_id == provider_payment_id)
    )
    assert onboarding is not None
    assert onboarding.status == OnboardingStatus.COMPLETED
    assert payment is not None
    assert payment.status == "paid"
    subscriptions = await harness.session.scalars(
        select(Subscription).where(Subscription.onboarding_id == onboarding_id)
    )
    subscription = subscriptions.one()
    assert subscription.business_account_id == onboarding.business_account_id
    plan = await ensure_pro_plan(harness)
    assert subscription.plan_id == plan.id
    assert subscription.status == "active"
    assert subscription.current_period_start is not None
    assert subscription.current_period_end is not None
    assert (
        subscription.current_period_end - subscription.current_period_start
        == timedelta(days=plan.duration_days)
    )
    assert payment.business_account_id == subscription.business_account_id
    assert payment.subscription_id == subscription.id
    assert len(harness.backend.activation_calls.calls) == 1
    assert len(harness.gateway.activate_bot.calls) == 1
    assert await harness.session.scalar(
        select(func.count())
        .select_from(Subscription)
        .where(Subscription.onboarding_id == onboarding_id)
    ) == 1

    async with harness.session_factory() as persisted_session:
        persisted_events = (
            await persisted_session.scalars(
                select(OutboxEvent)
            )
        ).all()

    assert len(persisted_events) == 1
    assert persisted_events[0].event_type == "onboarding.completed"
    assert persisted_events[0].event_id is not None
    assert persisted_events[0].payload["payment_id"]


@pytest.mark.asyncio
async def test_repeated_payment_event_recovers_after_temporary_activation_failure(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    provider_payment_id = await create_pending_payment(harness, onboarding_id)
    harness.payment_client.set_payment_status(provider_payment_id, "paid")
    harness.backend.activation_failure_once = True

    with pytest.raises(BusinessActivationError):
        await harness.service.handle_payment_success(provider_payment_id)

    failed = await harness.session.get(OnboardingSession, onboarding_id)
    assert failed is not None
    assert failed.status == OnboardingStatus.FAILED
    assert harness.publisher.events == [
        {
            "event": "onboarding.activation_failed",
            "onboarding_id": str(onboarding_id),
            "owner_tg_id": 123456789,
            "error_code": "business_activation_failed",
        }
    ]
    assert harness.gateway.activate_bot.calls == []

    await harness.service.handle_payment_success(provider_payment_id)

    completed = await harness.session.get(OnboardingSession, onboarding_id)
    assert completed is not None
    assert completed.status == OnboardingStatus.COMPLETED
    assert len(harness.backend.activation_calls.calls) == 2
    assert len(harness.gateway.activate_bot.calls) == 1
    assert harness.publisher.events[-1]["status"] == "success"


@pytest.mark.asyncio
async def test_paid_payment_retries_gateway_activation_without_new_payment(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    provider_payment_id = await create_pending_payment(harness, onboarding_id)
    harness.payment_client.set_payment_status(provider_payment_id, "paid")
    activation_calls = 0

    async def activate_bot(_request) -> SimpleNamespace:
        nonlocal activation_calls
        activation_calls += 1
        return SimpleNamespace(
            success=activation_calls > 1,
            message="Gateway runtime temporarily unavailable",
        )

    harness.gateway.activate_bot = activate_bot

    with pytest.raises(BotActivationError):
        await harness.service.handle_payment_success(provider_payment_id)

    failed = await harness.session.get(OnboardingSession, onboarding_id)
    paid_payment = await harness.session.scalar(
        select(Payment).where(Payment.provider_payment_id == provider_payment_id)
    )
    assert failed is not None
    assert failed.status == OnboardingStatus.FAILED
    assert paid_payment is not None
    assert paid_payment.status == "paid"

    await harness.service.retry(
        onboarding_id,
        return_url="https://example.test/return",
    )

    completed = await harness.session.get(OnboardingSession, onboarding_id)
    payment_count = await harness.session.scalar(
        select(func.count())
        .select_from(Payment)
        .where(Payment.onboarding_id == onboarding_id)
    )
    assert completed is not None
    assert completed.status == OnboardingStatus.COMPLETED
    assert len(harness.backend.activation_calls.calls) == 1
    assert activation_calls == 2
    assert payment_count == 1


@pytest.mark.asyncio
async def test_paid_retry_does_not_request_payment_when_provisioning_is_incomplete(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    provider_payment_id = await create_pending_payment(harness, onboarding_id)
    harness.payment_client.set_payment_status(provider_payment_id, "paid")
    await harness.service.payment_service.payment_success(provider_payment_id)

    onboarding = await harness.session.get(OnboardingSession, onboarding_id)
    assert onboarding is not None
    onboarding.bot_id = None
    onboarding.status = OnboardingStatus.FAILED
    await harness.session.commit()

    with pytest.raises(
        InvalidOnboardingStatusError,
        match="Payment is already paid",
    ):
        await harness.service.retry(
            onboarding_id,
            return_url="https://example.test/return",
        )

    payment_count = await harness.session.scalar(
        select(func.count())
        .select_from(Payment)
        .where(Payment.onboarding_id == onboarding_id)
    )
    assert payment_count == 1


@pytest.mark.asyncio
async def test_webhook_acknowledges_payment_when_activation_fails_and_notifies_user(
    onboarding_harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    provider_payment_id = await create_pending_payment(harness, onboarding_id)
    harness.payment_client.set_payment_status(provider_payment_id, "paid")

    async def fail_gateway_activation(_request) -> SimpleNamespace:
        return SimpleNamespace(
            success=False,
            message="Gateway runtime unavailable",
        )

    harness.gateway.activate_bot = fail_gateway_activation
    monkeypatch.setattr(
        PaymentService,
        "verify_payment_data",
        _AsyncCall(return_value=True),
    )
    webhook = YooKassaWebhook(
        type="notification",
        event="payment.succeeded",
        object={
            "id": provider_payment_id,
            "status": "succeeded",
            "amount": {"value": "1499.00", "currency": "RUB"},
            "created_at": "2026-10-04T00:00:00Z",
            "test": True,
            "paid": True,
            "refundable": True,
        },
    )

    response = await _process_payment_webhook(webhook, harness.service)

    assert response == {"status": "ok"}
    assert harness.publisher.events == [
        {
            "event": "onboarding.activation_failed",
            "onboarding_id": str(onboarding_id),
            "owner_tg_id": 123456789,
            "error_code": "bot_activation_failed",
        }
    ]


@pytest.mark.asyncio
async def test_retry_never_creates_payment_when_any_attempt_is_already_paid(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    provider_payment_id = await create_pending_payment(harness, onboarding_id)
    harness.payment_client.set_payment_status(provider_payment_id, "paid")
    await harness.service.payment_service.payment_success(provider_payment_id)

    harness.session.add(
        Payment(
            onboarding_id=onboarding_id,
            provider="mock",
            provider_payment_id="newer-pending-payment",
            amount=Decimal("1499.00"),
            currency="RUB",
            status="pending",
        )
    )
    onboarding = await harness.session.get(OnboardingSession, onboarding_id)
    assert onboarding is not None
    onboarding.status = OnboardingStatus.FAILED
    await harness.session.commit()

    await harness.service.retry(
        onboarding_id,
        return_url="https://example.test/return",
    )

    payment_count = await harness.session.scalar(
        select(func.count())
        .select_from(Payment)
        .where(Payment.onboarding_id == onboarding_id)
    )
    completed = await harness.session.get(OnboardingSession, onboarding_id)
    assert payment_count == 2
    assert completed is not None
    assert completed.status == OnboardingStatus.COMPLETED


@pytest.mark.asyncio
async def test_canceled_payment_allows_one_new_active_attempt(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    first_payment_id = await create_pending_payment(harness, onboarding_id)
    harness.payment_client.set_payment_status(first_payment_id, "canceled")

    await harness.service.handle_payment_canceled(first_payment_id)
    second_payment_id = await create_pending_payment(harness, onboarding_id)

    payments = list(
        (
            await harness.session.scalars(
                select(Payment)
                .where(Payment.onboarding_id == onboarding_id)
                .order_by(Payment.created_at, Payment.id)
            )
        ).all()
    )
    active_attempt_count = await harness.session.scalar(
        select(func.count())
        .select_from(Payment)
        .where(
            Payment.onboarding_id == onboarding_id,
            Payment.status.in_(("pending", "processing")),
        )
    )
    onboarding = await harness.session.get(OnboardingSession, onboarding_id)

    assert second_payment_id != first_payment_id
    assert [payment.status for payment in payments] == ["canceled", "pending"]
    assert active_attempt_count == 1
    assert onboarding is not None
    assert onboarding.status == OnboardingStatus.WAITING_PAYMENT
    assert harness.publisher.events[0]["status"] == "canceled"


@pytest.mark.asyncio
async def test_owner_can_cancel_pending_payment_and_create_new_attempt(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    first_payment_id = await create_pending_payment(harness, onboarding_id)

    cancelled = await harness.service.cancel_payment(
        onboarding_id,
        owner_tg_id=123456789,
    )

    assert cancelled.provider_payment_id == first_payment_id
    assert cancelled.status == "canceled"
    async with harness.session_factory() as session:
        onboarding = await OnboardingRepository(session).get_by_id(onboarding_id)
        first_payment = await PaymentRepository(session).get_by_provider_payment_id(
            first_payment_id
        )
    assert onboarding is not None
    assert onboarding.status == OnboardingStatus.CANCELED
    assert first_payment is not None
    assert first_payment.status == "canceled"

    second_payment_id = await create_pending_payment(harness, onboarding_id)
    assert second_payment_id != first_payment_id


@pytest.mark.asyncio
async def test_cancel_session_keeps_pending_payment_and_blocks_new_attempt(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    provider_payment_id = await create_pending_payment(harness, onboarding_id)

    canceled = await harness.service.cancel_session(
        onboarding_id,
        owner_tg_id=123456789,
    )

    payment = await harness.session.scalar(
        select(Payment).where(Payment.provider_payment_id == provider_payment_id)
    )
    assert canceled.status == OnboardingStatus.CANCELED
    assert payment is not None
    assert payment.status == "pending"
    with pytest.raises(InvalidOnboardingStatusError):
        await harness.service.create_payment(
            onboarding_id,
            return_url="https://example.test/return",
        )


@pytest.mark.asyncio
async def test_late_payment_completes_a_canceled_session(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    provider_payment_id = await create_pending_payment(harness, onboarding_id)
    await harness.service.cancel_session(onboarding_id, owner_tg_id=123456789)
    harness.payment_client.set_payment_status(provider_payment_id, "paid")

    await harness.service.handle_payment_success(provider_payment_id)

    onboarding = await harness.session.get(OnboardingSession, onboarding_id)
    assert onboarding is not None
    assert onboarding.status == OnboardingStatus.COMPLETED
    assert harness.publisher.events[-1]["status"] == "success"


@pytest.mark.asyncio
async def test_cancel_session_rejects_another_users_request(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)

    with pytest.raises(OnboardingOwnershipError):
        await harness.service.cancel_session(onboarding_id, owner_tg_id=999)


@pytest.mark.asyncio
async def test_cancel_payment_rejects_another_users_session(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    onboarding_id = await provision(harness)
    await create_pending_payment(harness, onboarding_id)

    with pytest.raises(OnboardingOwnershipError):
        await harness.service.cancel_payment(
            onboarding_id,
            owner_tg_id=999,
        )


@pytest.mark.asyncio
async def test_retry_after_gateway_timeout_reuses_created_resources(
    onboarding_harness: SimpleNamespace,
) -> None:
    harness = onboarding_harness
    await ensure_pro_plan(harness)
    onboarding = await harness.service.create_session(
        owner_tg_id=123456789,
        business_name="Test Salon",
        working_hours_start="09:00",
        working_hours_end="18:00",
        weekend_days=[5, 6],
        plan="pro",
    )
    harness.gateway.register_failure_once = True

    with pytest.raises(GatewayServiceError):
        await harness.service.provision_business(
            onboarding.id,
            "test-bot-token",
            bot_tg_id=8250868508,
        )

    failed = await harness.session.get(OnboardingSession, onboarding.id)
    assert failed is not None
    assert failed.status == OnboardingStatus.FAILED

    await harness.service.provision_business(
        onboarding.id,
        "test-bot-token",
        bot_tg_id=8250868508,
    )

    recovered = await harness.session.get(OnboardingSession, onboarding.id)
    assert recovered is not None
    assert recovered.status == OnboardingStatus.WAITING_PAYMENT
    assert recovered.business_id == 401
    assert recovered.bot_id == 8250868508
    assert harness.backend.businesses == {onboarding.id: 401}
    assert harness.gateway.bots == {"test-bot-token": 8250868508}
    assert harness.backend.create_calls == 2
    assert harness.gateway.register_calls == 2
