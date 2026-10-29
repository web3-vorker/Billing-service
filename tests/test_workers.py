from datetime import datetime, timedelta, timezone, time
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.workers as workers
from app.models import Base
from app.models.business_accounts import BusinessAccount
from app.models.onboarding_sessions import OnboardingSession
from app.models.payments import Payment
from app.models.plans import Plan
from app.models.subscriptions import Subscription
from app.models.users import User


@pytest_asyncio.fixture
async def worker_session_factory(tmp_path, monkeypatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'workers.db'}"
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(workers, "new_session", session_factory)
    yield session_factory
    await engine.dispose()


async def _create_user_and_account(
    session,
    *,
    telegram_id: int,
    status: str = "active",
    main_backend_business_id: int | None = 42,
    bot_tg_id: int | None = 77,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> tuple[User, BusinessAccount]:
    user = User(telegram_id=telegram_id)
    session.add(user)
    await session.flush()

    now = datetime.now(timezone.utc)
    account = BusinessAccount(
        owner_user_id=user.id,
        status=status,
        main_backend_business_id=main_backend_business_id,
        bot_tg_id=bot_tg_id,
        created_at=created_at or now,
        updated_at=updated_at or now,
    )
    session.add(account)
    await session.flush()
    return user, account


async def _create_plan(session) -> Plan:
    plan = Plan(
        code=f"plan-{datetime.now(timezone.utc).timestamp()}",
        name="Basic",
        price=Decimal("10.00"),
        currency="RUB",
        duration_days=30,
    )
    session.add(plan)
    await session.flush()
    return plan


async def _create_subscription(
    session,
    account: BusinessAccount,
    plan: Plan,
    *,
    period_end: datetime | None,
    status: str = "active",
) -> Subscription:
    subscription = Subscription(
        business_account_id=account.id,
        plan_id=plan.id,
        status=status,
        current_period_end=period_end,
    )
    session.add(subscription)
    await session.flush()
    return subscription


class _FakeBackendClient:
    calls: list[int] = []
    is_active = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def deactivate_business(self, request):
        self.calls.append(request.business_id)
        return type("Response", (), {"is_active": self.is_active})()


class _FakeGatewayClient:
    calls: list[int] = []
    success = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def deactivate_bot(self, request):
        self.calls.append(request.bot_tg_id)
        return type(
            "Response",
            (),
            {"success": self.success, "message": "failed"},
        )()


@pytest.mark.asyncio
async def test_expired_accounts_deactivate_external_resources_and_update_status(
    worker_session_factory,
    monkeypatch,
) -> None:
    _FakeBackendClient.calls = []
    _FakeGatewayClient.calls = []
    monkeypatch.setattr(workers, "BackendClient", _FakeBackendClient)
    monkeypatch.setattr(workers, "GatewayClient", _FakeGatewayClient)

    async with worker_session_factory() as session:
        _, account = await _create_user_and_account(session, telegram_id=1001)
        plan = await _create_plan(session)
        subscription = await _create_subscription(
            session,
            account,
            plan,
            period_end=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        account_id = account.id
        subscription_id = subscription.id
        await session.commit()

    assert await workers.deactivate_expired_accounts_once() == 1
    assert _FakeBackendClient.calls == [42]
    assert _FakeGatewayClient.calls == [77]

    async with worker_session_factory() as session:
        account = await session.get(BusinessAccount, account_id)
        subscription = await session.get(Subscription, subscription_id)
        assert account is not None
        assert subscription is not None
        assert account.status == "expired"
        assert subscription.status == "expired"


@pytest.mark.asyncio
async def test_expired_subscription_does_not_deactivate_account_with_valid_subscription(
    worker_session_factory,
    monkeypatch,
) -> None:
    _FakeBackendClient.calls = []
    _FakeGatewayClient.calls = []
    monkeypatch.setattr(workers, "BackendClient", _FakeBackendClient)
    monkeypatch.setattr(workers, "GatewayClient", _FakeGatewayClient)

    async with worker_session_factory() as session:
        _, account = await _create_user_and_account(session, telegram_id=1002)
        plan = await _create_plan(session)
        expired = await _create_subscription(
            session,
            account,
            plan,
            period_end=datetime.now(timezone.utc) - timedelta(days=1),
        )
        valid = await _create_subscription(
            session,
            account,
            plan,
            period_end=datetime.now(timezone.utc) + timedelta(days=10),
        )
        account_id = account.id
        expired_id = expired.id
        valid_id = valid.id
        await session.commit()

    assert await workers.deactivate_expired_accounts_once() == 0
    assert _FakeBackendClient.calls == []
    assert _FakeGatewayClient.calls == []

    async with worker_session_factory() as session:
        account = await session.get(BusinessAccount, account_id)
        expired = await session.get(Subscription, expired_id)
        valid = await session.get(Subscription, valid_id)
        assert account.status == "active"
        assert expired.status == "expired"
        assert valid.status == "active"


@pytest.mark.asyncio
async def test_failed_external_deactivation_keeps_subscription_retryable(
    worker_session_factory,
    monkeypatch,
) -> None:
    _FakeBackendClient.calls = []
    _FakeGatewayClient.calls = []
    monkeypatch.setattr(workers, "BackendClient", _FakeBackendClient)
    monkeypatch.setattr(workers, "GatewayClient", _FakeGatewayClient)
    monkeypatch.setattr(_FakeBackendClient, "is_active", True)

    async with worker_session_factory() as session:
        _, account = await _create_user_and_account(session, telegram_id=1009)
        plan = await _create_plan(session)
        subscription = await _create_subscription(
            session,
            account,
            plan,
            period_end=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        account_id = account.id
        subscription_id = subscription.id
        await session.commit()

    assert await workers.deactivate_expired_accounts_once() == 0
    assert _FakeBackendClient.calls == [42]
    assert _FakeGatewayClient.calls == []

    async with worker_session_factory() as session:
        account = await session.get(BusinessAccount, account_id)
        subscription = await session.get(Subscription, subscription_id)
        assert account.status == "active"
        assert subscription.status == "active"


@pytest.mark.asyncio
async def test_expiring_subscription_collection_only_returns_next_day(
    worker_session_factory,
) -> None:
    async with worker_session_factory() as session:
        user, account = await _create_user_and_account(
            session,
            telegram_id=1003,
        )
        plan = await _create_plan(session)
        soon = await _create_subscription(
            session,
            account,
            plan,
            period_end=datetime.now(timezone.utc) + timedelta(hours=12),
        )
        await _create_subscription(
            session,
            account,
            plan,
            period_end=datetime.now(timezone.utc) + timedelta(days=2),
        )
        soon_id = soon.id
        await session.commit()

    expiring = await workers.collect_expiring_subscriptions_once()

    assert [item.subscription_id for item in expiring] == [soon_id]
    assert expiring[0].owner_telegram_id == user.telegram_id


@pytest.mark.asyncio
async def test_cleanup_deletes_only_untouched_accounts_without_billing_records(
    worker_session_factory,
    monkeypatch,
) -> None:
    _FakeBackendClient.calls = []
    _FakeGatewayClient.calls = []
    monkeypatch.setattr(workers, "BackendClient", _FakeBackendClient)
    monkeypatch.setattr(workers, "GatewayClient", _FakeGatewayClient)

    old = datetime.now(timezone.utc) - timedelta(days=4)
    async with worker_session_factory() as session:
        _, eligible = await _create_user_and_account(
            session,
            telegram_id=1004,
            status="provisioning",
            created_at=old,
            updated_at=old,
        )
        eligible_id = eligible.id

        _, updated = await _create_user_and_account(
            session,
            telegram_id=1005,
            status="provisioning",
            main_backend_business_id=None,
            bot_tg_id=None,
            created_at=old,
            updated_at=old + timedelta(minutes=1),
        )
        updated_id = updated.id

        _, subscribed = await _create_user_and_account(
            session,
            telegram_id=1006,
            status="provisioning",
            main_backend_business_id=None,
            bot_tg_id=None,
            created_at=old,
            updated_at=old,
        )
        plan = await _create_plan(session)
        await _create_subscription(
            session,
            subscribed,
            plan,
            period_end=datetime.now(timezone.utc) + timedelta(days=30),
        )
        subscribed_id = subscribed.id

        _, paid = await _create_user_and_account(
            session,
            telegram_id=1007,
            status="provisioning",
            main_backend_business_id=None,
            bot_tg_id=None,
            created_at=old,
            updated_at=old,
        )
        session.add(
            Payment(
                business_account_id=paid.id,
                provider="test",
                amount=Decimal("10.00"),
                currency="RUB",
                status="canceled",
            )
        )
        paid_id = paid.id

        _, onboarded_payment = await _create_user_and_account(
            session,
            telegram_id=1008,
            status="provisioning",
            main_backend_business_id=None,
            bot_tg_id=None,
            created_at=old,
            updated_at=old,
        )
        onboarding = OnboardingSession(
            user_id=onboarded_payment.owner_user_id,
            business_account_id=onboarded_payment.id,
            owner_tg_id=1008,
            business_name="Test",
            working_hours_start=time(9),
            working_hours_end=time(18),
            weekend_days=[],
            plan="Basic",
            status="WAITING_PAYMENT",
        )
        session.add(onboarding)
        await session.flush()
        session.add(
            Payment(
                onboarding_id=onboarding.id,
                provider="test",
                amount=Decimal("10.00"),
                currency="RUB",
                status="canceled",
            )
        )
        onboarded_payment_id = onboarded_payment.id
        await session.commit()

    assert await workers.cleanup_unpaid_accounts_once() == 1

    async with worker_session_factory() as session:
        assert await session.get(BusinessAccount, eligible_id) is None
        assert await session.get(BusinessAccount, updated_id) is not None
        assert await session.get(BusinessAccount, subscribed_id) is not None
        assert await session.get(BusinessAccount, paid_id) is not None
        assert await session.get(BusinessAccount, onboarded_payment_id) is not None
    assert _FakeBackendClient.calls == [42]
    assert _FakeGatewayClient.calls == [77]
