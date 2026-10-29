from datetime import datetime, timedelta, timezone
from decimal import Decimal
import pytest
import pytest_asyncio
from types import SimpleNamespace
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from uuid import UUID, uuid4

from app.config.onboarding_config import config
from app.db.session import get_session
from app.exceptions.custom_exceptions import ActiveSubscriptionPlanConflictError
from app.models.base import Base
from app.models.onboarding_sessions import OnboardingSession
from app.models.payments import Payment
from app.models.subscriptions import Subscription
from app.repositories.business_account import BusinessAccountRepository
from app.repositories.plan import PlanRepository
from app.repositories.subscription import SubscriptionRepository
from app.repositories.user import UserRepository
from app.redis.connection import get_redis_client
from app.routers.main import app
from app.routers.internal.onboarding import get_onboarding_service
from app.schemas.business_account import BusinessAccountCreate
from app.schemas.plan import PlanCreate
from app.schemas.user import UserCreate
from app.services.business_account import BusinessAccountService
from app.services.plan import PlanService
from app.services.subscription import SubscriptionService
from app.services.user import UserService


class FakeRedis:
    async def eval(self, *_args, **_kwargs) -> int:
        return 0


@pytest_asyncio.fixture
async def api_client(tmp_path, monkeypatch: pytest.MonkeyPatch):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'onboarding-routes.db'}"
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_get_session():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[get_redis_client] = lambda: FakeRedis()
    monkeypatch.setattr(config, "billing_service_key", "route-test-key")

    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(
            transport=transport,
            base_url="http://onboarding.test",
        ) as client:
            yield client, session_factory
    finally:
        app.dependency_overrides.pop(get_session, None)
        app.dependency_overrides.pop(get_redis_client, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_create_and_get_onboarding_session_over_http(api_client) -> None:
    client, _session_factory = api_client
    headers = {
        "X-Billing-Service-Key": "route-test-key",
        "X-TG-ID": "123",
    }
    create_response = await client.post(
        "/internal/onboarding/sessions",
        headers=headers,
        json={
            "owner_tg_id": 123,
            "business_name": "Studio",
            "working_hours_start": "09:00",
            "working_hours_end": "18:00",
            "weekend_days": [6, 5, 6],
            "plan": "Pro",
        },
    )

    assert create_response.status_code == 201
    created = create_response.json()
    assert created["weekend_days"] == [5, 6]
    assert created["status"] == "CREATED"

    get_response = await client.get(
        f"/internal/onboarding/sessions/{created['id']}",
        headers=headers,
    )
    assert get_response.status_code == 200
    assert get_response.json()["id"] == created["id"]
    assert get_response.json()["business_name"] == "Studio"
    assert get_response.json()["working_hours_start"] == "09:00:00"


@pytest.mark.asyncio
async def test_get_or_create_user_is_idempotent_and_updates_profile(api_client) -> None:
    client, _session_factory = api_client
    headers = {
        "X-Billing-Service-Key": "route-test-key",
        "X-TG-ID": "123",
    }

    first_response = await client.post(
        "/internal/onboarding/users",
        headers=headers,
        json={
            "username": "owner",
            "first_name": "Alex",
            "last_name": "Smith",
        },
    )
    second_response = await client.post(
        "/internal/onboarding/users",
        headers=headers,
        json={
            "username": "owner_new",
            "first_name": "Alexandra",
        },
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    first_user = first_response.json()
    updated_user = second_response.json()
    assert updated_user["id"] == first_user["id"]
    assert updated_user["telegram_id"] == 123
    assert updated_user["username"] == "owner_new"
    assert updated_user["first_name"] == "Alexandra"
    assert updated_user["last_name"] == "Smith"
    assert updated_user["last_seen_at"] is not None


@pytest.mark.asyncio
async def test_get_or_create_user_requires_service_key_and_telegram_id(
    api_client,
) -> None:
    client, _session_factory = api_client

    missing_key_response = await client.post(
        "/internal/onboarding/users",
        headers={"X-TG-ID": "123"},
        json={},
    )
    missing_telegram_id_response = await client.post(
        "/internal/onboarding/users",
        headers={"X-Billing-Service-Key": "route-test-key"},
        json={},
    )

    assert missing_key_response.status_code == 422
    assert missing_telegram_id_response.status_code == 422


@pytest.mark.asyncio
async def test_get_plans_returns_active_database_plans(api_client) -> None:
    client, session_factory = api_client
    async with session_factory() as session:
        plans = PlanService(PlanRepository(session))
        active_plan = await plans.create(
            PlanCreate(
                code="starter",
                name="Starter",
                price="1250.50",
                currency="RUB",
                duration_days=30,
            )
        )
        await plans.create(
            PlanCreate(
                code="retired",
                name="Retired",
                price="999.00",
                currency="RUB",
                duration_days=30,
                is_active=False,
            )
        )
        await session.commit()

    response = await client.get(
        "/internal/onboarding/plans",
        headers={"X-Billing-Service-Key": "route-test-key"},
    )

    assert response.status_code == 200
    response_plans = response.json()["plans"]
    assert [plan["id"] for plan in response_plans] == [str(active_plan.id)]
    assert response_plans[0]["code"] == "starter"
    assert response_plans[0]["price"] == "1250.50"
    assert response_plans[0]["currency"] == "RUB"


@pytest.mark.asyncio
async def test_payment_histories_return_safe_fields_and_enforce_ownership(
    api_client,
) -> None:
    client, session_factory = api_client
    async with session_factory() as session:
        users = UserService(session, UserRepository(session))
        accounts = BusinessAccountService(
            BusinessAccountRepository(session),
            SubscriptionRepository(session),
            PlanRepository(session),
        )
        owner = await users.get_or_create_user(UserCreate(telegram_id=123))
        other_owner = await users.get_or_create_user(UserCreate(telegram_id=456))
        account = await accounts.create(
            BusinessAccountCreate(
                owner_user_id=owner.id,
                business_name="Owner business",
            )
        )
        foreign_account = await accounts.create(
            BusinessAccountCreate(
                owner_user_id=other_owner.id,
                business_name="Other business",
            )
        )
        session.add_all(
            [
                Payment(
                    user_id=owner.id,
                    business_account_id=account.id,
                    provider="yookassa",
                    provider_payment_id="owner-payment",
                    idempotency_key="owner-idempotency-secret",
                    payment_type="renewal",
                    confirmation_url="https://payment.example/private",
                    amount=Decimal("1499.00"),
                    currency="RUB",
                    status="paid",
                    error_message="private internal error",
                ),
                Payment(
                    user_id=owner.id,
                    business_account_id=account.id,
                    provider="yookassa",
                    provider_payment_id="older-owner-payment",
                    payment_type="initial",
                    amount=Decimal("899.00"),
                    currency="RUB",
                    status="paid",
                    created_at=datetime(2024, 1, 1),
                ),
                Payment(
                    user_id=other_owner.id,
                    business_account_id=foreign_account.id,
                    provider="yookassa",
                    provider_payment_id="foreign-payment",
                    payment_type="initial",
                    amount=Decimal("999.00"),
                    currency="RUB",
                    status="paid",
                ),
            ]
        )
        await session.commit()

    headers = {
        "X-Billing-Service-Key": "route-test-key",
        "X-TG-ID": "123",
    }
    history_response = await client.get(
        "/internal/onboarding/payments",
        headers=headers,
        params={"user_id": str(other_owner.id)},
    )
    user_payment_page_response = await client.get(
        "/internal/onboarding/payments",
        headers=headers,
        params={"offset": "1", "limit": "1"},
    )
    account_history_response = await client.get(
        "/internal/onboarding/business-accounts/payments",
        headers=headers,
        params={
            "business_account_id": str(account.id),
            "offset": "1",
            "limit": "1",
        },
    )
    foreign_history_response = await client.get(
        "/internal/onboarding/business-accounts/payments",
        headers=headers,
        params={"business_account_id": str(foreign_account.id)},
    )
    missing_account_response = await client.get(
        "/internal/onboarding/business-accounts/payments",
        headers=headers,
        params={"business_account_id": str(uuid4())},
    )
    unknown_user_response = await client.get(
        "/internal/onboarding/payments",
        headers={
            "X-Billing-Service-Key": "route-test-key",
            "X-TG-ID": "999",
        },
    )

    assert history_response.status_code == 200
    assert user_payment_page_response.status_code == 200
    assert account_history_response.status_code == 200, account_history_response.text
    assert foreign_history_response.status_code == 404
    assert missing_account_response.status_code == 404
    assert unknown_user_response.status_code == 404
    history = history_response.json()["payments"]
    user_payment_page = user_payment_page_response.json()["payments"]
    account_history = account_history_response.json()["payments"]
    assert len(history) == 2
    assert len(account_history) == 1
    assert account_history[0]["amount"] == "899.00"
    assert [payment["amount"] for payment in history] == ["1499.00", "899.00"]
    assert len(user_payment_page) == 1
    assert user_payment_page[0]["amount"] == "899.00"
    assert history[0]["amount"] == "1499.00"
    assert history[0]["currency"] == "RUB"
    assert history[0]["payment_type"] == "renewal"
    assert history[0]["status"] == "paid"
    assert "created_at" in history[0]
    assert set(history[0]) == {
        "created_at",
        "amount",
        "currency",
        "payment_type",
        "status",
    }


@pytest.mark.asyncio
async def test_list_business_accounts_returns_only_the_telegram_owner_accounts(
    api_client,
) -> None:
    client, session_factory = api_client
    async with session_factory() as session:
        users = UserService(session, UserRepository(session))
        accounts = BusinessAccountService(
            BusinessAccountRepository(session),
            SubscriptionRepository(session),
            PlanRepository(session),
        )
        owner = await users.get_or_create_user(UserCreate(telegram_id=123))
        other_owner = await users.get_or_create_user(UserCreate(telegram_id=456))
        await accounts.create(
            BusinessAccountCreate(
                owner_user_id=owner.id,
                business_name="Owner studio",
            )
        )
        await accounts.create(
            BusinessAccountCreate(
                owner_user_id=other_owner.id,
                business_name="Other studio",
            )
        )
        await session.commit()

    headers = {
        "X-Billing-Service-Key": "route-test-key",
        "X-TG-ID": "123",
    }
    response = await client.get(
        "/internal/onboarding/business-accounts",
        headers=headers,
    )
    assert response.status_code == 200
    assert [
        account["business_name"]
        for account in response.json()["business_accounts"]
    ] == ["Owner studio"]

    unknown_user_response = await client.get(
        "/internal/onboarding/business-accounts",
        headers={**headers, "X-TG-ID": "789"},
    )
    assert unknown_user_response.status_code == 200
    assert unknown_user_response.json() == {"business_accounts": []}


@pytest.mark.asyncio
async def test_dashboard_summary_counts_only_unexpired_active_subscriptions(
    api_client,
) -> None:
    client, session_factory = api_client
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        users = UserService(session, UserRepository(session))
        accounts = BusinessAccountService(
            BusinessAccountRepository(session),
            SubscriptionRepository(session),
            PlanRepository(session),
        )
        plans = PlanService(PlanRepository(session))
        subscriptions = SubscriptionService(SubscriptionRepository(session))
        owner = await users.get_or_create_user(UserCreate(telegram_id=123))
        foreign_owner = await users.get_or_create_user(UserCreate(telegram_id=456))
        plan = await plans.create(
            PlanCreate(
                code="dashboard-plan",
                name="Dashboard plan",
                price=Decimal("100.00"),
                duration_days=30,
            )
        )
        active_account = await accounts.create(
            BusinessAccountCreate(owner_user_id=owner.id)
        )
        expired_account = await accounts.create(
            BusinessAccountCreate(owner_user_id=owner.id)
        )
        canceled_account = await accounts.create(
            BusinessAccountCreate(owner_user_id=owner.id)
        )
        await accounts.create(BusinessAccountCreate(owner_user_id=owner.id))
        foreign_account = await accounts.create(
            BusinessAccountCreate(owner_user_id=foreign_owner.id)
        )
        active_subscription = await subscriptions.create(active_account.id, plan.id)
        expired_subscription = await subscriptions.create(expired_account.id, plan.id)
        canceled_subscription = await subscriptions.create(canceled_account.id, plan.id)
        foreign_subscription = await subscriptions.create(foreign_account.id, plan.id)
        await subscriptions.set_period(
            active_subscription.id,
            now,
            now + timedelta(days=10),
        )
        await subscriptions.set_period(
            expired_subscription.id,
            now - timedelta(days=10),
            now - timedelta(days=1),
        )
        await subscriptions.set_period(
            canceled_subscription.id,
            now,
            now + timedelta(days=20),
        )
        await subscriptions.set_period(
            foreign_subscription.id,
            now,
            now + timedelta(days=5),
        )
        await subscriptions.update_status(canceled_subscription.id, "canceled")
        await session.commit()

    headers = {
        "X-Billing-Service-Key": "route-test-key",
        "X-TG-ID": "123",
    }
    response = await client.get(
        "/internal/onboarding/business-accounts/dashboard",
        headers=headers,
    )
    assert response.status_code == 200
    assert response.json()["business_count"] == 4
    assert response.json()["active_subscription_count"] == 1
    assert response.json()["next_subscription_end"].startswith(
        (now + timedelta(days=10)).date().isoformat()
    )

    missing_user_response = await client.get(
        "/internal/onboarding/business-accounts/dashboard",
        headers={**headers, "X-TG-ID": "789"},
    )
    assert missing_user_response.status_code == 200
    assert missing_user_response.json() == {
        "business_count": 0,
        "active_subscription_count": 0,
        "next_subscription_end": None,
    }


@pytest.mark.asyncio
async def test_get_business_account_details_is_owner_scoped_and_includes_plan(
    api_client,
) -> None:
    client, session_factory = api_client
    async with session_factory() as session:
        users = UserService(session, UserRepository(session))
        accounts = BusinessAccountService(
            BusinessAccountRepository(session),
            SubscriptionRepository(session),
            PlanRepository(session),
        )
        plans = PlanService(PlanRepository(session))
        subscriptions = SubscriptionService(SubscriptionRepository(session))
        owner = await users.get_or_create_user(UserCreate(telegram_id=123))
        other_owner = await users.get_or_create_user(UserCreate(telegram_id=456))
        account = await accounts.create(
            BusinessAccountCreate(
                owner_user_id=owner.id,
                main_backend_business_id=42,
                gateway_bot_id=77,
                bot_tg_id=9001,
                bot_username="studio_bot",
                business_name="Owner studio",
                status="active",
            )
        )
        plan = await plans.create(
            PlanCreate(
                code="pro",
                name="Pro",
                price="1499.00",
                currency="RUB",
                duration_days=30,
            )
        )
        subscription = await subscriptions.create(account.id, plan.id)
        await subscriptions.set_period(
            subscription.id,
            datetime(2026, 10, 1),
            datetime(2026, 10, 31),
        )
        foreign_account = await accounts.create(
            BusinessAccountCreate(owner_user_id=other_owner.id)
        )
        await session.commit()

    headers = {
        "X-Billing-Service-Key": "route-test-key",
        "X-TG-ID": "123",
    }
    response = await client.get(
        f"/internal/onboarding/business-accounts/{account.id}",
        headers=headers,
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["business_account"]["business_name"] == "Owner studio"
    assert payload["business_account"]["bot_tg_id"] == 9001
    assert payload["business_account"]["bot_username"] == "studio_bot"
    assert payload["subscription"]["status"] == "active"
    assert payload["subscription"]["current_period_end"].startswith("2026-10-31")
    assert payload["plan"]["code"] == "pro"

    foreign_response = await client.get(
        f"/internal/onboarding/business-accounts/{foreign_account.id}",
        headers=headers,
    )
    assert foreign_response.status_code == 404
    missing_owner_response = await client.get(
        f"/internal/onboarding/business-accounts/{account.id}",
        headers={**headers, "X-TG-ID": "789"},
    )
    assert missing_owner_response.status_code == 404


@pytest.mark.asyncio
async def test_create_session_requires_service_key(api_client) -> None:
    client, _session_factory = api_client

    response = await client.post(
        "/internal/onboarding/sessions",
        headers={
            "X-Billing-Service-Key": "wrong-key",
            "X-TG-ID": "123",
        },
        json={
            "owner_tg_id": 123,
            "business_name": "Studio",
            "working_hours_start": "09:00",
            "working_hours_end": "18:00",
            "weekend_days": [],
            "plan": "Pro",
        },
    )

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_provision_returns_clear_conflict_for_different_active_plan(
    api_client,
) -> None:
    client, _session_factory = api_client
    onboarding_id = UUID("00000000-0000-0000-0000-000000000010")

    class PlanConflictService:
        async def provision_business(
            self,
            _onboarding_id: UUID,
            _bot_token: str,
            *,
            bot_tg_id: int,
        ) -> None:
            assert bot_tg_id == 456
            raise ActiveSubscriptionPlanConflictError(
                "У бизнеса уже активна подписка «Pro». Нельзя оформить тариф «Base»."
            )

    app.dependency_overrides[get_onboarding_service] = PlanConflictService
    try:
        response = await client.post(
            f"/internal/onboarding/sessions/{onboarding_id}/provision",
            headers={
                "X-Billing-Service-Key": "route-test-key",
                "X-TG-ID": "123",
            },
            json={"bot_token": "test-bot-token", "bot_tg_id": 456},
        )
    finally:
        app.dependency_overrides.pop(get_onboarding_service, None)

    assert response.status_code == 409
    assert response.json()["error"] == "active_subscription_plan_conflict"
    assert "активна подписка «Pro»" in response.json()["message"]


@pytest.mark.asyncio
async def test_create_session_rejects_invalid_hours_and_weekend_days(api_client) -> None:
    client, _session_factory = api_client
    headers = {
        "X-Billing-Service-Key": "route-test-key",
        "X-TG-ID": "123",
    }

    response = await client.post(
        "/internal/onboarding/sessions",
        headers=headers,
        json={
            "owner_tg_id": 123,
            "business_name": "Studio",
            "working_hours_start": "18:00",
            "working_hours_end": "09:00",
            "weekend_days": [7],
            "plan": "Pro",
        },
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_create_session_persists_json_serializable_data(api_client) -> None:
    client, session_factory = api_client
    response = await client.post(
        "/internal/onboarding/sessions",
        headers={
            "X-Billing-Service-Key": "route-test-key",
            "X-TG-ID": "123",
        },
        json={
            "owner_tg_id": 123,
            "business_name": "Studio",
            "working_hours_start": "09:00",
            "working_hours_end": "18:00",
            "weekend_days": [5],
            "plan": "Pro",
        },
    )
    assert response.status_code == 201
    async with session_factory() as session:
        record = await session.get(
            OnboardingSession,
            UUID(response.json()["id"]),
        )
    assert record is not None
    assert record.weekend_days == [5]


@pytest.mark.asyncio
async def test_retry_endpoint_forwards_return_url_to_service(api_client) -> None:
    client, _session_factory = api_client
    onboarding_id = UUID("00000000-0000-0000-0000-000000000001")

    class RetryService:
        async def retry(self, session_id: UUID, return_url: str) -> None:
            assert session_id == onboarding_id
            assert return_url == "https://t.me/onboarding_bot"

    app.dependency_overrides[get_onboarding_service] = RetryService
    try:
        response = await client.post(
            f"/internal/onboarding/sessions/{onboarding_id}/retry",
            params={"return_url": "https://t.me/onboarding_bot"},
            headers={"X-Billing-Service-Key": "route-test-key"},
        )
    finally:
        app.dependency_overrides.pop(get_onboarding_service, None)

    assert response.status_code == 200
    assert response.json()["success"] is True


@pytest.mark.asyncio
async def test_cancel_payment_endpoint_scopes_payment_to_session_owner(api_client) -> None:
    client, _session_factory = api_client
    onboarding_id = UUID("00000000-0000-0000-0000-000000000002")
    payment_id = "provider-payment-1"

    class CancelService:
        async def cancel_payment(
            self,
            onboarding_id: UUID,
            owner_tg_id: int,
            provider_payment_id: str | None,
        ):
            assert onboarding_id == UUID("00000000-0000-0000-0000-000000000002")
            assert owner_tg_id == 123
            assert provider_payment_id == payment_id
            return SimpleNamespace(
                provider_payment_id=payment_id,
                status="canceled",
            )

    app.dependency_overrides[get_onboarding_service] = CancelService
    try:
        response = await client.post(
            f"/internal/onboarding/sessions/{onboarding_id}/payment/cancel",
            headers={
                "X-Billing-Service-Key": "route-test-key",
                "X-TG-ID": "123",
            },
            json={"provider_payment_id": payment_id},
        )
    finally:
        app.dependency_overrides.pop(get_onboarding_service, None)

    assert response.status_code == 200
    assert response.json() == {
        "provider_payment_id": payment_id,
        "status": "canceled",
        "cancelled": True,
    }


@pytest.mark.asyncio
async def test_cancel_session_endpoint_scopes_to_owner(api_client) -> None:
    client, _session_factory = api_client
    onboarding_id = UUID("00000000-0000-0000-0000-000000000003")

    class CancelSessionService:
        async def cancel_session(self, session_id: UUID, owner_tg_id: int):
            assert session_id == onboarding_id
            assert owner_tg_id == 123
            return SimpleNamespace(id=session_id, status="CANCELED")

    app.dependency_overrides[get_onboarding_service] = CancelSessionService
    try:
        response = await client.post(
            f"/internal/onboarding/sessions/{onboarding_id}/cancel",
            headers={
                "X-Billing-Service-Key": "route-test-key",
                "X-TG-ID": "123",
            },
        )
    finally:
        app.dependency_overrides.pop(get_onboarding_service, None)

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "onboarding_id": str(onboarding_id),
        "status": "CANCELED",
    }


@pytest.mark.asyncio
async def test_renew_subscription_requires_and_forwards_idempotency_key(
    api_client,
) -> None:
    client, session_factory = api_client
    account_id = UUID("00000000-0000-0000-0000-000000000004")
    owner_id = UUID("00000000-0000-0000-0000-000000000005")
    async with session_factory() as session:
        user = await UserService(
            session,
            UserRepository(session),
        ).get_or_create_user(
            UserCreate(
                telegram_id=123,
                username="owner",
            )
        )
        await session.commit()
    owner_id = user.id
    calls: list[dict] = []

    class RenewalService:
        async def renew_subscription(
            self,
            business_account_id: UUID,
            owner_user_id: UUID,
            return_url: str,
            idempotency_key: str,
        ) -> dict:
            calls.append(
                {
                    "business_account_id": business_account_id,
                    "owner_user_id": owner_user_id,
                    "return_url": return_url,
                    "idempotency_key": idempotency_key,
                }
            )
            return {"payment_type": "renewal"}

    app.dependency_overrides[get_onboarding_service] = RenewalService
    try:
        response = await client.post(
            "/internal/onboarding/renew-subscription",
            params={
                "business_account_id": str(account_id),
                "return_url": "https://t.me/onboarding_bot",
            },
            headers={
                "X-Billing-Service-Key": "route-test-key",
                "X-TG-ID": "123",
                "Idempotency-Key": "renewal-request-1",
            },
        )
        missing_key_response = await client.post(
            "/internal/onboarding/renew-subscription",
            params={
                "business_account_id": str(account_id),
                "return_url": "https://t.me/onboarding_bot",
            },
            headers={
                "X-Billing-Service-Key": "route-test-key",
                "X-TG-ID": "123",
            },
        )
        unknown_owner_response = await client.post(
            "/internal/onboarding/renew-subscription",
            params={
                "business_account_id": str(account_id),
                "return_url": "https://t.me/onboarding_bot",
            },
            headers={
                "X-Billing-Service-Key": "route-test-key",
                "X-TG-ID": "999",
                "Idempotency-Key": "unknown-owner-request",
            },
        )
    finally:
        app.dependency_overrides.pop(get_onboarding_service, None)

    assert response.status_code == 200
    assert response.json()["payment_response"] == {"payment_type": "renewal"}
    assert calls == [
        {
            "business_account_id": account_id,
            "owner_user_id": owner_id,
            "return_url": "https://t.me/onboarding_bot",
            "idempotency_key": "renewal-request-1",
        }
    ]
    assert missing_key_response.status_code == 422
    assert unknown_owner_response.status_code == 404
    assert unknown_owner_response.status_code == 404
