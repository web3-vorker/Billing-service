from uuid import UUID

from sqlalchemy.exc import IntegrityError

from app.exceptions.custom_exceptions import (
    BusinessAccountConflictError,
    OnboardingOwnershipError,
)
from app.models.business_accounts import BusinessAccount
from app.repositories.business_account import BusinessAccountRepository
from app.repositories.plan import PlanRepository
from app.repositories.subscription import SubscriptionRepository
from app.schemas.business_account import (
    BusinessAccountCreate,
    BusinessAccountDetailsResponse,
    BusinessAccountResponse,
    BusinessAccountUpdate,
)
from app.schemas.plan import PlanResponse
from app.schemas.subscription import SubscriptionResponse


class BusinessAccountService:
    def __init__(
        self,
        repository: BusinessAccountRepository,
        subscription_repository: SubscriptionRepository,
        plan_repository: PlanRepository,
    ) -> None:
        self.repository = repository
        self.subscription_repository = subscription_repository
        self.plan_repository = plan_repository

    async def create(self, data: BusinessAccountCreate) -> BusinessAccount:
        existing_accounts = await self.repository.find_by_identifiers(
            main_backend_business_id=data.main_backend_business_id,
            gateway_bot_id=data.gateway_bot_id,
            bot_tg_id=data.bot_tg_id,
        )
        if len(existing_accounts) > 1:
            raise BusinessAccountConflictError(
                "Business and Telegram bot identifiers are linked to different accounts"
            )
        if existing_accounts:
            existing_account = existing_accounts[0]
            if existing_account.owner_user_id != data.owner_user_id:
                raise OnboardingOwnershipError(
                    "The business or Telegram bot belongs to another user"
                )
            if existing_account.main_backend_business_id not in (None, data.main_backend_business_id):
                raise BusinessAccountConflictError(
                    "Business account has a conflicting Main Backend business ID"
                )
            if existing_account.gateway_bot_id not in (None, data.gateway_bot_id):
                raise BusinessAccountConflictError(
                    "Business account has a conflicting Gateway bot ID"
                )
            if existing_account.bot_tg_id not in (None, data.bot_tg_id):
                raise BusinessAccountConflictError(
                    "Business account has a conflicting Telegram bot ID"
                )
            return existing_account
        
        return await self.repository.create(data)

    async def get_by_id(
        self,
        account_id: UUID,
        owner_user_id: UUID,
    ) -> BusinessAccount | None:
        return await self.repository.get_owned(account_id, owner_user_id)

    async def get_owned(
        self,
        account_id: UUID,
        owner_user_id: UUID,
    ) -> BusinessAccount | None:
        return await self.repository.get_owned(account_id, owner_user_id)

    async def get_by_bot_tg_id(self, bot_tg_id: int) -> BusinessAccount | None:
        return await self.repository.get_by_bot_tg_id(bot_tg_id)

    async def get_details(
        self,
        account_id: UUID,
        owner_user_id: UUID,
    ) -> BusinessAccountDetailsResponse | None:
        account = await self.repository.get_owned(account_id, owner_user_id)
        if account is None:
            return None

        subscription = await self.subscription_repository.get_active_for_business(
            account_id
        )
        if subscription is None:
            subscriptions = await self.subscription_repository.list_for_business(
                account_id
            )
            subscription = subscriptions[0] if subscriptions else None

        plan_response = None
        subscription_response = None
        if subscription is not None:
            plan = await self.plan_repository.get_by_id(subscription.plan_id)
            if plan is None:
                raise RuntimeError(
                    f"Plan {subscription.plan_id} for subscription "
                    f"{subscription.id} was not found"
                )
            plan_response = PlanResponse.model_validate(plan)
            subscription_response = SubscriptionResponse.model_validate(subscription)

        return BusinessAccountDetailsResponse(
            business_account=BusinessAccountResponse.model_validate(account),
            subscription=subscription_response,
            plan=plan_response,
        )

    async def list_for_owner(
        self,
        owner_user_id: UUID,
    ) -> list[BusinessAccount]:
        return await self.repository.list_for_owner(owner_user_id)

    async def update(
        self,
        account_id: UUID,
        owner_user_id: UUID,
        data: BusinessAccountUpdate,
    ) -> BusinessAccount | None:
        return await self.repository.update(account_id, owner_user_id, data)

    async def set_provisioned_resources(
        self,
        account_id: UUID,
        owner_user_id: UUID,
        data: BusinessAccountUpdate,
    ) -> BusinessAccount | None:
        if (
            data.main_backend_business_id is None
            or data.gateway_bot_id is None
        ):
            raise ValueError(
                "Both Main Backend business ID and Gateway bot ID are required"
            )
        account = await self.repository.get_owned(account_id, owner_user_id)
        if account is None:
            return None
        return await self.repository.set_provisioned_resources(
            account_id=account_id,
            owner_user_id=owner_user_id,
            data=data,
        )

    async def get_or_create_provisioned(
        self,
        data: BusinessAccountCreate,
    ) -> BusinessAccount:
        if (
            data.main_backend_business_id is None
            or data.gateway_bot_id is None
            or data.bot_tg_id is None
        ):
            raise ValueError(
                "Provisioned accounts require Main Backend, Gateway, and Telegram IDs"
            )

        existing_accounts = await self.repository.find_by_identifiers(
            main_backend_business_id=data.main_backend_business_id,
            gateway_bot_id=data.gateway_bot_id,
            bot_tg_id=data.bot_tg_id,
        )

        if len(existing_accounts) > 1:
            raise BusinessAccountConflictError(
                "Main Backend business and Telegram bot are linked to different accounts"
            )

        if existing_accounts:
            account = existing_accounts[0]
            if account.owner_user_id != data.owner_user_id:
                raise OnboardingOwnershipError(
                    "The business or Telegram bot belongs to another user"
                )
            for field in (
                "main_backend_business_id",
                "gateway_bot_id",
                "bot_tg_id",
            ):
                existing_value = getattr(account, field)
                requested_value = getattr(data, field)
                if existing_value not in (None, requested_value):
                    raise BusinessAccountConflictError(
                        f"Business account has a conflicting {field}"
                    )

            account = await self.repository.set_provisioned_resources(
                account_id=account.id,
                owner_user_id=data.owner_user_id,
                data=BusinessAccountUpdate(
                    main_backend_business_id=data.main_backend_business_id,
                    gateway_bot_id=data.gateway_bot_id,
                    bot_tg_id=data.bot_tg_id,
                    bot_username=data.bot_username,
                    business_name=data.business_name,
                ),
            )
            if account is None:
                raise OnboardingOwnershipError()
            return account

        try:
            return await self.repository.create(data)
        except IntegrityError:
            await self.repository.session.rollback()
            existing_accounts = await self.repository.find_by_identifiers(
                main_backend_business_id=data.main_backend_business_id,
                gateway_bot_id=data.gateway_bot_id,
                bot_tg_id=data.bot_tg_id,
            )
            if not existing_accounts:
                raise
            if len(existing_accounts) > 1:
                raise BusinessAccountConflictError(
                    "Main Backend business and Telegram bot are linked to different accounts"
                )
            existing = existing_accounts[0]
            if existing.owner_user_id != data.owner_user_id:
                raise OnboardingOwnershipError(
                    "The business or Telegram bot belongs to another user"
                )
            return await self.get_or_create_provisioned(data)
