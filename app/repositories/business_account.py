from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.business_accounts import BusinessAccount
from app.schemas.business_account import BusinessAccountCreate, BusinessAccountUpdate


class BusinessAccountRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        data: BusinessAccountCreate,
    ) -> BusinessAccount:
        now = datetime.now(timezone.utc)
        account = BusinessAccount(
            **data.model_dump(),
            created_at=now,
            updated_at=now,
        )
        self.session.add(account)
        await self.session.flush()
        return account

    async def get_by_id(self, account_id: UUID) -> BusinessAccount | None:
        result = await self.session.execute(
            select(BusinessAccount).where(BusinessAccount.id == account_id)
        )
        return result.scalar_one_or_none()

    async def get_by_bot_tg_id(self, bot_tg_id: int) -> BusinessAccount | None:
        result = await self.session.execute(
            select(BusinessAccount).where(BusinessAccount.bot_tg_id == bot_tg_id)
        )
        return result.scalar_one_or_none()

    async def get_owned(
        self,
        account_id: UUID,
        owner_user_id: UUID,
    ) -> BusinessAccount | None:
        result = await self.session.execute(
            select(BusinessAccount).where(
                BusinessAccount.id == account_id,
                BusinessAccount.owner_user_id == owner_user_id,
            )
        )
        return result.scalar_one_or_none()

    async def list_for_owner(
        self,
        owner_user_id: UUID,
    ) -> list[BusinessAccount]:
        result = await self.session.execute(
            select(BusinessAccount)
            .where(BusinessAccount.owner_user_id == owner_user_id)
            .order_by(BusinessAccount.created_at.desc(), BusinessAccount.id.desc())
        )
        return list(result.scalars().all())

    async def find_by_identifiers(
        self,
        *,
        main_backend_business_id: int | None = None,
        gateway_bot_id: int | None = None,
        bot_tg_id: int | None = None,
    ) -> list[BusinessAccount]:
        identifiers = [
            column == value
            for column, value in (
                (BusinessAccount.main_backend_business_id, main_backend_business_id),
                (BusinessAccount.gateway_bot_id, gateway_bot_id),
                (BusinessAccount.bot_tg_id, bot_tg_id),
            )
            if value is not None
        ]
        if not identifiers:
            return []

        result = await self.session.execute(
            select(BusinessAccount)
            .where(or_(*identifiers))
            .order_by(BusinessAccount.created_at, BusinessAccount.id)
        )
        return list(result.scalars().all())

    async def update(
        self,
        account_id: UUID,
        owner_user_id: UUID,
        data: BusinessAccountUpdate,
    ) -> BusinessAccount | None:
        values = data.model_dump(exclude_unset=True)
        if not values:
            return await self.get_owned(account_id, owner_user_id)
        await self.session.execute(
            update(BusinessAccount)
            .where(
                BusinessAccount.id == account_id,
                BusinessAccount.owner_user_id == owner_user_id,
            )
            .values(**values, updated_at=datetime.now(timezone.utc))
        )
        return await self.get_owned(account_id, owner_user_id)

    async def set_provisioned_resources(
        self,
        account_id: UUID,
        owner_user_id: UUID,
        data: BusinessAccountUpdate,
    ) -> BusinessAccount | None:
        values = data.model_dump(exclude_unset=True, exclude_none=True)
        values["updated_at"] = datetime.now(timezone.utc)
        await self.session.execute(
            update(BusinessAccount)
            .where(
                BusinessAccount.id == account_id,
                BusinessAccount.owner_user_id == owner_user_id,
            )
            .values(**values)
        )
        return await self.get_owned(account_id, owner_user_id)
