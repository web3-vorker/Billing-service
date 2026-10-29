"""Repository для работы с платежами"""
from datetime import datetime, timezone
from uuid import UUID
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.custom_exceptions import PaymentIdempotencyConflictError
from app.models.payments import Payment
from app.models.onboarding_sessions import OnboardingSession
from app.models.subscriptions import Subscription
from app.schemas.payment import PaymentCreate


class PaymentRepository:
    """
    Repository для работы с платежами
    
    Обеспечивает CRUD операции и атомарные обновления для таблицы payments.
    Поддерживает идемпотентность операций через get_or_create.
    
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

    async def reserve_attempt(
        self,
        payment_data: PaymentCreate
    ) -> Payment:
        """
        Return an existing paid/active attempt or reserve a new one.

        Locking the owning onboarding row serializes concurrent API calls.
        """
        if payment_data.payment_type == "upgrade":
            raise ValueError("Upgrade payments are not implemented")

        if payment_data.payment_type == "renewal":
            if (
                payment_data.subscription_id is None
                or payment_data.business_account_id is None
                or payment_data.idempotency_key is None
            ):
                raise ValueError(
                    "Renewal payments require subscription, business account, "
                    "and idempotency identifiers"
                )

            await self.session.execute(
                select(Subscription.id)
                .where(Subscription.id == payment_data.subscription_id)
                .with_for_update()
            )

            existing_by_key = await self.get_by_idempotency_key(
                payment_data.idempotency_key
            )
            if existing_by_key is not None:
                if (
                    existing_by_key.subscription_id != payment_data.subscription_id
                    or existing_by_key.business_account_id
                    != payment_data.business_account_id
                    or existing_by_key.payment_type != payment_data.payment_type
                    or existing_by_key.amount != payment_data.amount
                    or existing_by_key.currency != payment_data.currency
                ):
                    raise PaymentIdempotencyConflictError()
                return existing_by_key

            active_renewal = await self.get_active_renewal(
                payment_data.subscription_id
            )
            if active_renewal is not None:
                return active_renewal
        elif payment_data.onboarding_id is not None:
            await self.session.execute(
                select(OnboardingSession.id)
                .where(OnboardingSession.id == payment_data.onboarding_id)
                .with_for_update()
            )

            existing = await self.get_latest_paid_or_active(
                payment_data.onboarding_id
            )
            if existing:
                return existing

        payment = Payment(**payment_data.model_dump())
        self.session.add(payment)
        await self.session.flush()
        return payment

    async def get_by_idempotency_key(self, idempotency_key: str) -> Payment | None:
        result = await self.session.execute(
            select(Payment)
            .where(Payment.idempotency_key == idempotency_key)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_active_renewal(self, subscription_id: UUID) -> Payment | None:
        result = await self.session.execute(
            select(Payment)
            .where(
                Payment.subscription_id == subscription_id,
                Payment.payment_type == "renewal",
                Payment.status.in_(("pending", "processing")),
            )
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_latest_paid_or_active(self, onboarding_id: UUID) -> Payment | None:
        result = await self.session.execute(
            select(Payment)
            .where(
                Payment.onboarding_id == onboarding_id,
                Payment.status.in_(("paid", "pending", "processing")),
            )
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_latest_active(self, onboarding_id: UUID) -> Payment | None:
        result = await self.session.execute(
            select(Payment)
            .where(
                Payment.onboarding_id == onboarding_id,
                Payment.status.in_(("pending", "processing")),
            )
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_payments(
        self,
        offset: int,
        limit: int,
        user_id: UUID,
        business_account_id: UUID | None = None,
    ) -> list[Payment]:
        filters = [Payment.user_id == user_id]
        if business_account_id is not None:
            filters.append(Payment.business_account_id == business_account_id)

        result = await self.session.execute(
            select(Payment)
            .where(*filters)
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .offset(offset)
            .limit(limit)
        )
        return list(result.scalars().all())

    async def has_paid_payment(self, onboarding_id: UUID) -> bool:
        result = await self.session.execute(
            select(Payment.id)
            .where(
                Payment.onboarding_id == onboarding_id,
                Payment.status == "paid",
            )
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def get_by_provider_payment_id(self, provider_payment_id: str) -> Payment | None:
        """
        Получить платёж по ID платежа от провайдера
        
        Args:
            provider_payment_id: ID платежа от провайдера
            
        Returns:
            Платёж или None если не найден
        """
        result = await self.session.execute(
            select(Payment)
            .where(Payment.provider_payment_id == provider_payment_id)
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def get_by_onboarding_id(self, onboarding_id: UUID) -> Payment | None:
        """
        Получить платёж по ID онбординг сессии
        
        Args:
            onboarding_id: UUID онбординг сессии
            
        Returns:
            Платёж или None если не найден
        """
        result = await self.session.execute(
            select(Payment)
            .where(Payment.onboarding_id == onboarding_id)
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def update_provider_payment(
        self,
        payment_id: UUID,
        provider_payment_id: str,
        confirmation_url: str | None,
        status: str,
    ) -> None:
        """
        Обновить provider_payment_id после создания платежа
        
        Сохраняет ID платежа от провайдера сразу после создания,
        чтобы не потерять связь при падении процесса.
        
        Args:
            payment_id: Внутренний ID платежа
            provider_payment_id: ID платежа в системе провайдера
        """
        await self.session.execute(
            update(Payment)
            .where(Payment.id == payment_id)
            .values(
                provider_payment_id=provider_payment_id,
                confirmation_url=confirmation_url,
                status=status,
                updated_at=datetime.now(timezone.utc),
            )
        )

    async def mark_paid(self, provider_payment_id: str) -> None:
        """
        Пометить платёж как успешно оплаченный
        
        Вызывается после получения webhook от платёжного провайдера
        о успешной оплате.
        
        Args:
            payment_id: ID платежа
            provider_payment_id: ID платежа в системе провайдера
            attempts: Количество попыток обработки
        """
        now = datetime.now(timezone.utc)
        await self.session.execute(
            update(Payment)
            .where(Payment.provider_payment_id == provider_payment_id)
            .values(
                status="paid",
                paid_at=func.coalesce(Payment.paid_at, now),
                updated_at=now,
            )
        )

    async def mark_canceled(self, provider_payment_id: str) -> bool:
        """
        Пометить платёж как отменённый
        
        Вызывается после получения webhook от платёжного провайдера
        об отмене платежа.
        
        Args:
            provider_payment_id: ID платежа в системе провайдера
        """
        result = await self.session.execute(
            update(Payment)
            .where(
                Payment.provider_payment_id == provider_payment_id,
                Payment.status.in_(("processing", "pending")),
            )
            .values(
                status="canceled",
                provider_payment_id=provider_payment_id,
                updated_at=datetime.now(timezone.utc),
            )
        )
        return result.rowcount == 1

    async def mark_failed(
        self,
        payment_id: UUID,
        provider_payment_id: str | None,
        attempts: int,
        error_message: str | None = None,
    ) -> None:
        """
        Пометить платёж как неудачный
        
        Вызывается при ошибках создания или обработки платежа.
        
        Args:
            payment_id: ID платежа
            provider_payment_id: ID платежа в системе провайдера (если есть)
            attempts: Количество попыток обработки
            error_message: Сообщение об ошибке
        """
        await self.session.execute(
            update(Payment)
            .where(Payment.id == payment_id)
            .values(
                status="failed",
                provider_payment_id=provider_payment_id,
                attempts=attempts,
                error_message=error_message,
                updated_at=datetime.now(timezone.utc),
            )
        )

    async def mark_pending(
        self,
        payment_id: UUID,
        attempts: int,
    ) -> None:
        """
        Вернуть платёж в статус pending
        
        Используется для retry после временных ошибок.
        Позволяет повторно обработать платёж.
        
        Args:
            payment_id: ID платежа
            attempts: Обновлённое количество попыток
        """
        await self.session.execute(
            update(Payment)
            .where(Payment.id == payment_id)
            .values(
                status="pending",
                attempts=attempts,
                updated_at=datetime.now(timezone.utc),
            )
        )