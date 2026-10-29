from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.models.subscriptions import Subscription
from app.models.subscription_events import SubscriptionEvent
from app.repositories.subscription import SubscriptionRepository


class SubscriptionService:
    def __init__(self, repository: SubscriptionRepository) -> None:
        self.repository = repository

    async def create(
        self,
        business_account_id: UUID,
        plan_id: UUID,
        onboarding_id: UUID | None = None,
    ) -> Subscription:
        return await self.repository.create(
            business_account_id=business_account_id,
            plan_id=plan_id,
            onboarding_id=onboarding_id,
        )

    async def get_by_id(self, subscription_id: UUID) -> Subscription | None:
        return await self.repository.get_by_id(subscription_id)

    async def get_by_onboarding_id(self, onboarding_id: UUID) -> Subscription | None:
        return await self.repository.get_by_onboarding_id(onboarding_id)

    async def get_active_for_business(
        self,
        business_account_id: UUID,
    ) -> Subscription | None:
        return await self.repository.get_active_for_business(business_account_id)

    async def get_renewable_for_business(
        self,
        business_account_id: UUID,
    ) -> Subscription | None:
        return await self.repository.get_renewable_for_business(
            business_account_id
        )

    async def list_for_business(
        self,
        business_account_id: UUID,
    ) -> list[Subscription]:
        return await self.repository.list_for_business(business_account_id)

    async def update_status(
        self,
        subscription_id: UUID,
        status: str,
    ) -> Subscription | None:
        return await self.repository.update_status(subscription_id, status)

    async def set_period(
        self,
        subscription_id: UUID,
        period_start: datetime,
        period_end: datetime,
    ) -> Subscription | None:
        if period_end <= period_start:
            raise ValueError("Subscription period end must be after its start")
        return await self.repository.set_period(
            subscription_id=subscription_id,
            period_start=period_start,
            period_end=period_end,
        )

    async def apply_renewal(
        self,
        payment_id: UUID,
        subscription_id: UUID,
        duration_days: int,
    ) -> SubscriptionEvent:
        if duration_days <= 0:
            raise ValueError("Subscription duration must be positive")

        subscription = await self.repository.get_by_id_for_update(subscription_id)
        if subscription is None:
            raise RuntimeError(
                f"Subscription {subscription_id} was not found for renewal"
            )

        event = await self.repository.get_renewal_event(payment_id)
        if event is not None:
            await self.repository.session.commit()
            return event

        now_utc = datetime.now(timezone.utc)
        current_period_end = subscription.current_period_end
        if current_period_end is not None and current_period_end.tzinfo is None:
            current_period_end = current_period_end.replace(tzinfo=timezone.utc)
        period_start = max(now_utc, current_period_end or now_utc)
        period_end = period_start + timedelta(days=duration_days)

        await self.repository.set_period(
            subscription_id=subscription_id,
            period_start=period_start,
            period_end=period_end,
            status="active",
        )
        event = await self.repository.create_renewal_event(
            payment_id=payment_id,
            subscription_id=subscription_id,
            period_start=period_start,
            period_end=period_end,
        )
        self.repository.session.add(event)
        return event
