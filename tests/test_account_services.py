from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.exceptions.custom_exceptions import OnboardingOwnershipError
from app.models import Base
from app.repositories.business_account import BusinessAccountRepository
from app.repositories.plan import PlanRepository
from app.repositories.subscription import SubscriptionRepository
from app.repositories.user import UserRepository
from app.schemas.business_account import BusinessAccountResponse
from app.schemas.business_account import BusinessAccountCreate, BusinessAccountUpdate
from app.schemas.plan import PlanCreate, PlanResponse, PlanUpdate
from app.schemas.subscription import SubscriptionResponse
from app.schemas.user import UserCreate, UserResponse, UserUpdate
from app.services.business_account import BusinessAccountService
from app.services.plan import PlanService
from app.services.subscription import SubscriptionService
from app.services.user import UserService


@pytest_asyncio.fixture
async def db_session(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'account-services.db'}"
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session

    await engine.dispose()


@pytest.mark.asyncio
async def test_user_and_business_account_services(db_session) -> None:
    users = UserService(db_session, UserRepository(db_session))
    accounts = BusinessAccountService(
        BusinessAccountRepository(db_session),
        SubscriptionRepository(db_session),
        PlanRepository(db_session),
    )

    user = await users.get_or_create_user(
        UserCreate(
            telegram_id=123456,
            username="owner",
            first_name="Business",
            last_name="Owner",
        )
    )
    assert await users.get_by_telegram_id(123456) == user
    assert UserResponse.model_validate(user).telegram_id == 123456

    updated_user = await users.update_profile(
        user.id,
        UserUpdate(username="owner_new", first_name="New"),
    )
    assert updated_user is not None
    assert updated_user.username == "owner_new"
    assert updated_user.last_name == "Owner"

    account = await accounts.create(
        BusinessAccountCreate(owner_user_id=user.id, business_name="Studio")
    )
    assert account.updated_at == account.created_at
    second_account = await accounts.create(
        BusinessAccountCreate(owner_user_id=user.id, business_name="Second studio")
    )
    assert second_account.id != account.id
    assert await accounts.repository.find_by_identifiers() == []
    assert await accounts.get_owned(account.id, user.id) == account
    assert await accounts.get_owned(account.id, uuid4()) is None
    assert await accounts.get_by_id(account.id, uuid4()) is None
    assert await accounts.update(
        account.id,
        uuid4(),
        BusinessAccountUpdate(status="hijacked"),
    ) is None
    assert BusinessAccountResponse.model_validate(account).owner_user_id == user.id

    provisioned = await accounts.set_provisioned_resources(
        account.id,
        user.id,
        BusinessAccountUpdate(
            main_backend_business_id=42,
            gateway_bot_id=77,
            bot_tg_id=9001,
            bot_username="studio_bot",
        ),
    )
    assert provisioned is not None
    assert provisioned.main_backend_business_id == 42
    assert provisioned.gateway_bot_id == 77
    assert provisioned.bot_tg_id == 9001
    for identifier in (
        {"main_backend_business_id": 42},
        {"gateway_bot_id": 77},
        {"bot_tg_id": 9001},
    ):
        assert await accounts.repository.find_by_identifiers(**identifier) == [
            account
        ]
    assert set(await accounts.list_for_owner(user.id)) == {account, second_account}
    reused = await accounts.get_or_create_provisioned(
        BusinessAccountCreate(
            owner_user_id=user.id,
            main_backend_business_id=42,
            gateway_bot_id=77,
            bot_tg_id=9001,
            business_name=None,
        )
    )
    assert reused.id == account.id
    assert reused.business_name == "Studio"
    another_user = await users.get_or_create_user(UserCreate(telegram_id=654321))
    with pytest.raises(OnboardingOwnershipError):
        await accounts.get_or_create_provisioned(
            BusinessAccountCreate(
                owner_user_id=another_user.id,
                main_backend_business_id=42,
                gateway_bot_id=77,
                bot_tg_id=9001,
            )
        )
    cleared = await accounts.update(
        account.id,
        user.id,
        BusinessAccountUpdate(business_name=None),
    )
    assert cleared is not None
    assert cleared.business_name is None


@pytest.mark.asyncio
async def test_plan_and_subscription_services(db_session) -> None:
    users = UserService(db_session, UserRepository(db_session))
    accounts = BusinessAccountService(
        BusinessAccountRepository(db_session),
        SubscriptionRepository(db_session),
        PlanRepository(db_session),
    )
    plans = PlanService(PlanRepository(db_session))
    subscriptions = SubscriptionService(SubscriptionRepository(db_session))

    user = await users.get_or_create_user(UserCreate(telegram_id=123456))
    account = await accounts.create(BusinessAccountCreate(owner_user_id=user.id))
    plan = await plans.create(
        PlanCreate(
            code="basic",
            name="Basic",
            price=Decimal("990.00"),
            currency="RUB",
            duration_days=30,
        )
    )
    assert await plans.get_by_code("basic") == plan
    assert await plans.list_active() == [plan]
    assert PlanResponse.model_validate(plan).price == Decimal("990.00")
    updated_plan = await plans.update(plan.id, PlanUpdate(is_active=False))
    assert updated_plan is not None
    assert not updated_plan.is_active

    subscription = await subscriptions.create(account.id, plan.id)
    assert await subscriptions.get_by_id(subscription.id) == subscription
    assert await subscriptions.get_active_for_business(account.id) is None

    start = datetime.now(timezone.utc)
    end = start + timedelta(days=30)
    activated = await subscriptions.set_period(subscription.id, start, end)
    assert activated is not None
    assert activated.status == "active"
    assert activated.current_period_start == start
    assert activated.current_period_end == end
    assert await subscriptions.get_active_for_business(account.id) == activated
    assert await subscriptions.list_for_business(account.id) == [activated]
    subscription_response = SubscriptionResponse.model_validate(activated)
    assert subscription_response.business_account_id == account.id
    assert subscription_response.current_period_end == end

    with pytest.raises(ValueError, match="period end must be after"):
        await subscriptions.set_period(subscription.id, end, start)

    details = await accounts.get_details(account.id, user.id)
    assert details is not None
    assert details.business_account.id == account.id
    assert details.business_account.bot_tg_id is None
    assert details.subscription is not None
    assert details.subscription.status == "active"
    assert details.subscription.current_period_end == end
    assert details.plan is not None
    assert details.plan.code == "basic"
    assert await accounts.get_details(account.id, uuid4()) is None
