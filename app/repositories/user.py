from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.users import User
from app.schemas.user import UserCreate, UserUpdate


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, data: UserCreate) -> User:
        user = User(**data.model_dump())
        self.session.add(user)
        await self.session.flush()
        return user

    async def get_by_id(self, user_id: UUID) -> User | None:
        result = await self.session.execute(
            select(User).where(User.id == user_id)
        )
        return result.scalar_one_or_none()

    async def get_by_telegram_id(self, telegram_id: int) -> User | None:
        result = await self.session.execute(
            select(User)
            .where(User.telegram_id == telegram_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def update_profile(
        self,
        user_id: UUID,
        data: UserUpdate,
    ) -> User | None:
        values = data.model_dump(exclude_unset=True)
        values.pop("last_seen_at", None)
        if not values:
            return await self.get_by_id(user_id)
        values["updated_at"] = datetime.now(timezone.utc)
        await self.session.execute(
            update(User)
            .where(User.id == user_id)
            .values(**values)
        )
        return await self.get_by_id(user_id)

    async def touch_last_seen(self, user_id: UUID) -> User | None:
        now = datetime.now(timezone.utc)
        await self.session.execute(
            update(User)
            .where(User.id == user_id)
            .values(last_seen_at=now, updated_at=now)
        )
        return await self.get_by_id(user_id)
