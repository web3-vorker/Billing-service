"""Repository для работы с онбординг сессиями"""
from datetime import datetime
from typing import Optional, List, Tuple
from uuid import UUID

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.business_accounts import BusinessAccount
from app.models.onboarding_sessions import OnboardingSession
from app.models.subscriptions import Subscription
from app.models.users import User
from app.schemas.onboarding import OnboardingSessionCreate, OnboardingSessionUpdate


class OnboardingRepository:
    """
    Repository для работы с онбординг сессиями
    
    Обеспечивает CRUD операции для таблицы onboarding_sessions.
    Отвечает только за работу с БД, без бизнес-логики.
    
    Attributes:
        session: Асинхронная сессия SQLAlchemy
    """
    
    def __init__(self, session: AsyncSession):
        """
        Инициализация репозитория
        
        Args:
            session: Асинхронная сессия SQLAlchemy
        """
        self.session = session

    async def create(self, session_data: OnboardingSessionCreate) -> OnboardingSession:
        """
        Создать новую онбординг сессию
        
        Args:
            session_data: Данные для создания сессии
            
        Returns:
            Созданная онбординг сессия
        """
        onboarding = OnboardingSession(**session_data.model_dump())
        self.session.add(onboarding)
        await self.session.flush()  # Flush для получения ID без commit
        return onboarding

    async def get_by_id(self, session_id: UUID) -> Optional[OnboardingSession]:
        """
        Получить онбординг сессию по ID
        
        Args:
            session_id: UUID сессии
            
        Returns:
            Онбординг сессия или None если не найдена
        """
        result = await self.session.execute(
            select(OnboardingSession).where(OnboardingSession.id == session_id)
        )
        return result.scalar_one_or_none()

    async def get_by_owner_tg_id(self, tg_id: int) -> List[OnboardingSession]:
        """
        Получить все онбординг сессии пользователя
        
        Args:
            tg_id: Telegram ID пользователя
            
        Returns:
            Список сессий, отсортированных по дате создания (новые первые)
        """
        result = await self.session.execute(
            select(OnboardingSession)
            .where(OnboardingSession.owner_tg_id == tg_id)
            .order_by(OnboardingSession.created_at.desc())
        )
        return list(result.scalars().all())

    async def get_dashboard_for_user(self, telegram_id: int) -> Tuple[UUID, int, int, datetime | None]:
        stmt = (
            select(
                User.id.label("user_id"),
                func.count(func.distinct(BusinessAccount.id)).label("business_accounts_count"),
                func.count(Subscription.id).label("subscriptions_count"),
                func.min(Subscription.current_period_end).label("earliest_end_date"),
            )
            .outerjoin(BusinessAccount, User.id == BusinessAccount.owner_user_id)
            .outerjoin(
                Subscription,
                and_(
                    BusinessAccount.id == Subscription.business_account_id,
                    Subscription.status == "active",
                ),
            )
            .where(User.telegram_id == telegram_id)
            .group_by(User.id)
    )
    
        result = await self.session.execute(stmt)
        return result.first()

    async def get_latest_for_business_account(
        self,
        business_account_id: UUID,
    ) -> Optional[OnboardingSession]:
        """Получить последнюю онбординг-сессию для бизнес-аккаунта."""
        result = await self.session.execute(
            select(OnboardingSession)
            .where(OnboardingSession.business_account_id == business_account_id)
            .order_by(OnboardingSession.created_at.desc(), OnboardingSession.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def update_status(self, session_id: UUID, status: str) -> OnboardingSession:
        """
        Обновить статус онбординг сессии
        
        Args:
            session_id: UUID сессии
            status: Новый статус (CREATED, WAITING_PAYMENT, COMPLETED и т.д.)
            
        Returns:
            Обновлённая онбординг сессия
        """
        await self.session.execute(
            update(OnboardingSession)
            .where(OnboardingSession.id == session_id)
            .values(status=status, updated_at=datetime.utcnow())
        )
        return await self.get_by_id(session_id)

    async def update(self, session_id: UUID, data: OnboardingSessionUpdate) -> OnboardingSession:
        """
        Обновить данные онбординг сессии
        
        Args:
            session_id: UUID сессии
            data: Данные для обновления (только заполненные поля)
            
        Returns:
            Обновлённая онбординг сессия
        """
        update_data = data.model_dump(exclude_unset=True)
        update_data["updated_at"] = datetime.utcnow()
        
        await self.session.execute(
            update(OnboardingSession)
            .where(OnboardingSession.id == session_id)
            .values(**update_data)
        )
        return await self.get_by_id(session_id)

    async def set_business_id(self, session_id: UUID, business_id: int) -> OnboardingSession:
        """
        Сохранить ID бизнеса в онбординг сессии
        
        Вызывается после успешного создания бизнеса в Main Backend.
        
        Args:
            session_id: UUID сессии
            business_id: ID созданного бизнеса
            
        Returns:
            Обновлённая онбординг сессия
        """
        await self.session.execute(
            update(OnboardingSession)
            .where(OnboardingSession.id == session_id)
            .values(business_id=business_id, updated_at=datetime.utcnow())
        )
        return await self.get_by_id(session_id)

    async def set_bot_id(self, session_id: UUID, bot_id: int) -> OnboardingSession:
        """
        Сохранить Telegram ID бота в онбординг сессии
        
        Вызывается после успешной регистрации бота в Gateway.
        
        Args:
            session_id: UUID сессии
            bot_id: Telegram ID зарегистрированного бота
            
        Returns:
            Обновлённая онбординг сессия
        """
        await self.session.execute(
            update(OnboardingSession)
            .where(OnboardingSession.id == session_id)
            .values(bot_id=bot_id, updated_at=datetime.utcnow())
        )
        return await self.get_by_id(session_id)

    async def set_business_account_id(
        self,
        session_id: UUID,
        business_account_id: UUID,
    ) -> OnboardingSession:
        await self.session.execute(
            update(OnboardingSession)
            .where(OnboardingSession.id == session_id)
            .values(
                business_account_id=business_account_id,
                updated_at=datetime.utcnow(),
            )
        )
        return await self.get_by_id(session_id)

    async def complete(self, session_id: UUID) -> OnboardingSession:
        """
        Завершить онбординг сессию
        
        Устанавливает статус COMPLETED и время завершения.
        Вызывается после успешной активации бизнеса и бота.
        
        Args:
            session_id: UUID сессии
            
        Returns:
            Завершённая онбординг сессия
        """
        now = datetime.utcnow()
        await self.session.execute(
            update(OnboardingSession)
            .where(OnboardingSession.id == session_id)
            .values(status="COMPLETED", completed_at=now, updated_at=now)
        )
        return await self.get_by_id(session_id)

    async def fail(self, session_id: UUID) -> OnboardingSession:
        """
        Пометить онбординг сессию как FAILED
        
        Вызывается при ошибках в процессе онбординга.
        Позволяет позже повторить операцию через retry.
        
        Args:
            session_id: UUID сессии
            
        Returns:
            Онбординг сессия со статусом FAILED
        """
        await self.session.execute(
            update(OnboardingSession)
            .where(OnboardingSession.id == session_id)
            .values(status="FAILED", updated_at=datetime.utcnow())
        )
        return await self.get_by_id(session_id)
