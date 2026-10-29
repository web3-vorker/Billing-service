from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from uuid import UUID

from app.models.users import User
from app.repositories.user import UserRepository
from app.schemas.user import UserCreate, UserUpdate


class UserService:
    def __init__(self, session: AsyncSession, repository: UserRepository) -> None:
        self.session = session
        self.repository = repository

    async def get_by_id(self, user_id: UUID) -> User | None:
        return await self.repository.get_by_id(user_id)

    async def get_by_telegram_id(self, telegram_id: int) -> User | None:
        return await self.repository.get_by_telegram_id(telegram_id)

    async def get_or_create_user(self, data: UserCreate) -> User:
        async with self.session.begin_nested():
            user = await self.repository.get_by_telegram_id(data.telegram_id)
            if user is None:
                try:
                    user = await self.repository.create(data)
                except IntegrityError:
                    user = await self.repository.get_by_telegram_id(data.telegram_id)
                    if user is None:
                        raise

            if any(
                value is not None
                for value in (data.username, data.first_name, data.last_name)
            ):
                profile_data = UserUpdate(
                    **{
                        field: value
                        for field, value in {
                            "username": data.username,
                            "first_name": data.first_name,
                            "last_name": data.last_name,
                        }.items()
                        if value is not None
                    }
                )
                updated_user = await self.repository.update_profile(
                    user_id=user.id,
                    data=profile_data,
                )
                if updated_user is None:
                    raise RuntimeError(
                        f"User {user.id} disappeared while updating its profile"
                    )
                user = updated_user

            updated_user = await self.repository.touch_last_seen(user.id)
            if updated_user is None:
                raise RuntimeError(
                    f"User {user.id} disappeared while updating last-seen timestamp"
                )
            return updated_user

    async def update_profile(
        self,
        user_id: UUID,
        data: UserUpdate,
    ) -> User | None:
        return await self.repository.update_profile(
            user_id=user_id,
            data=data,
        )

    async def touch_last_seen(self, user_id: UUID) -> User | None:
        return await self.repository.touch_last_seen(user_id)
