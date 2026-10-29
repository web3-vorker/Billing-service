from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.business_accounts import BusinessAccount
from app.models.subscriptions import Subscription
from app.models.subscription_events import SubscriptionEvent



class SubscriptionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        business_account_id: UUID,
        plan_id: UUID,
        onboarding_id: UUID | None = None,
        status: str = "pending",
    ) -> Subscription:
        subscription = Subscription(
            business_account_id=business_account_id,
            plan_id=plan_id,
            onboarding_id=onboarding_id,
            status=status,
        )
        self.session.add(subscription)
        await self.session.flush()
        return subscription

    async def get_by_id(self, subscription_id: UUID) -> Subscription | None:
        result = await self.session.execute(
            select(Subscription).where(Subscription.id == subscription_id)
        )
        return result.scalar_one_or_none()

    async def get_by_id_for_update(
        self,
        subscription_id: UUID,
    ) -> Subscription | None:
        result = await self.session.execute(
            select(Subscription)
            .where(Subscription.id == subscription_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_by_onboarding_id(
        self,
        onboarding_id: UUID,
    ) -> Subscription | None:
        result = await self.session.execute(
            select(Subscription)
            .where(Subscription.onboarding_id == onboarding_id)
            .order_by(Subscription.created_at.desc(), Subscription.id.desc())
            .limit(1)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_active_for_business(
        self,
        business_account_id: UUID,
    ) -> Subscription | None:
        result = await self.session.execute(
            select(Subscription)
            .where(
                Subscription.business_account_id == business_account_id,
                Subscription.status == "active",
            )
            .order_by(
                Subscription.current_period_end.desc(),
                Subscription.created_at.desc(),
                Subscription.id.desc(),
            )
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_active_period_ends_for_owner(
        self,
        owner_user_id: UUID,
    ) -> list[datetime | None]:
        result = await self.session.execute(
            select(Subscription.current_period_end)
            .join(
                BusinessAccount,
                Subscription.business_account_id == BusinessAccount.id,
            )
            .where(
                BusinessAccount.owner_user_id == owner_user_id,
                Subscription.status == "active",
            )
        )
        return list(result.scalars().all())

    async def get_renewable_for_business(
        self,
        business_account_id: UUID,
    ) -> Subscription | None:
        result = await self.session.execute(
            select(Subscription)
            .where(
                Subscription.business_account_id == business_account_id,
                Subscription.status.in_(("active", "expired")),
            )
            .order_by(
                Subscription.current_period_end.desc(),
                Subscription.created_at.desc(),
                Subscription.id.desc(),
            )
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_renewal_event(
        self,
        payment_id: UUID,
    ) -> SubscriptionEvent | None:
        result = await self.session.execute(
            select(SubscriptionEvent).where(
                SubscriptionEvent.payment_id == payment_id
            )
        )
        return result.scalar_one_or_none()

    async def create_renewal_event(
        self,
        payment_id: UUID,
        subscription_id: UUID,
        period_start: datetime,
        period_end: datetime,
    ) -> SubscriptionEvent:
        event = SubscriptionEvent(
            payment_id=payment_id,
            subscription_id=subscription_id,
            event_type="renewal",
            period_start=period_start,
            period_end=period_end,
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def list_for_business(
        self,
        business_account_id: UUID,
    ) -> list[Subscription]:
        result = await self.session.execute(
            select(Subscription)
            .where(Subscription.business_account_id == business_account_id)
            .order_by(Subscription.created_at.desc(), Subscription.id.desc())
        )
        return list(result.scalars().all())

    async def update_status(
        self,
        subscription_id: UUID,
        status: str,
    ) -> Subscription | None:
        await self.session.execute(
            update(Subscription)
            .where(Subscription.id == subscription_id)
            .values(status=status, updated_at=datetime.now(timezone.utc))
        )
        return await self.get_by_id(subscription_id)

    async def set_period(
        self,
        subscription_id: UUID,
        period_start: datetime,
        period_end: datetime,
        status: str = "active",
    ) -> Subscription | None:
        now = datetime.now(timezone.utc)
        await self.session.execute(
            update(Subscription)
            .where(Subscription.id == subscription_id)
            .values(
                started_at=period_start,
                current_period_start=period_start,
                current_period_end=period_end,
                status=status,
                updated_at=now,
            )
        )
        return await self.get_by_id(subscription_id)
