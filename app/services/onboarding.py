"""Service для бизнес-логики онбординга и оркестрации"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from uuid import UUID

import httpx
from redis.exceptions import RedisError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.payment.payment_client import PaymentClient
from app.models.onboarding_sessions import OnboardingSession
from app.models.outbox_events import OutboxEvent
from app.models.payments import Payment
from app.models.plans import Plan
from app.models.subscriptions import Subscription
from app.models.users import User
from app.repositories.onboarding import OnboardingRepository
from app.repositories.payment import PaymentRepository
from app.schemas.backend import ActivateBusinessRequest, CreateBusinessRequest
from app.schemas.gateway import ActivateBotRequest, RegisterBotRequest
from app.schemas.onboarding import (
    OnboardingSessionCreate,
    OnboardingSessionResponse,
    OnboardingSessionUpdate,
    OnboardingStatus,
)
from app.schemas.business_account import (
    BusinessAccountDashboardResponse,
    BusinessAccountCreate,
    BusinessAccountResponse,
    BusinessAccountUpdate,
)
from app.schemas.payment import PaymentCreate, PaymentResponse
from app.schemas.user import UserCreate
from app.clients.backend import BackendClient
from app.clients.gateway import GatewayClient
from app.exceptions.custom_exceptions import (
    InvalidOnboardingStatusError,
    OnboardingSessionNotFoundError,
    BusinessCreationError,
    BotRegistrationError,
    BusinessActivationError,
    BotActivationError,
    BackendServiceError,
    GatewayServiceError,
    BotAlreadyRegisteredError,
    PaymentNotFoundError,
    PaymentFailedError,
    PaymentServiceError,
    OnboardingOwnershipError,
    BusinessAccountConflictError,
    ActiveSubscriptionPlanConflictError,
    InvalidPlanError,
)
from app.services.business_account import BusinessAccountService
from app.services.payment import PaymentService
from app.services.plan import PlanService
from app.services.subscription import SubscriptionService
from app.services.user import UserService
from app.redis.events import OnboardingEventPublisher
from app.utils.logger import logger


class OnboardingService:
    """
    Service для оркестрации процесса онбординга бизнесов
    
    Координирует весь жизненный цикл подключения бизнеса к системе:
        1. Создание онбординг сессии
        2. Провизионинг (создание Business + регистрация Bot)
        3. Создание платежа через YooKassa
        4. Обработка webhook после оплаты
        5. Активация Business и Bot
        6. Создание подписки
        7. Завершение онбординга
    
    Интегрируется с:
        - Main Backend: управление бизнесами
        - Gateway: управление Telegram ботами
        - YooKassa: обработка платежей
    
    Обеспечивает:
        - Отслеживание статуса через status в БД
        - Rollback при ошибках (статус FAILED)
        - Retry механизм для восстановления
        - Детальное логирование ошибок
    
    Attributes:
        repo: Repository для онбординг сессий
        payment_repo: Repository для платежей
        session: Асинхронная сессия SQLAlchemy
        backend_client: HTTP клиент для Main Backend
        gateway_client: HTTP клиент для Gateway
    """
    
    def __init__(
        self,
        repo: OnboardingRepository,
        payment_service: PaymentService,
        user_service: UserService,
        business_account_service: BusinessAccountService,
        session: AsyncSession,
        backend_client: BackendClient,
        gateway_client: GatewayClient,
        publisher: OnboardingEventPublisher,
        subscription_service: SubscriptionService | None = None,
        plan_service: PlanService | None = None,
    ):
        """
        Инициализация OnboardingService
        
        Args:
            repo: Repository для онбординг сессий
            payment_service: Service для работы с платежами
            user_service: Service для работы с пользователями
            business_account_service: Service для работы с бизнес аккаунтами
            subscription_service: Service для работы с подписками
            session: Асинхронная сессия SQLAlchemy
            backend_client: Клиент для Main Backend
            gateway_client: Клиент для Gateway
        """
        self.repo = repo
        self.payment_service = payment_service
        self.user_service = user_service
        self.business_account_service = business_account_service
        self.subscription_service = subscription_service
        self.plan_service = plan_service
        self.session = session
        self.backend_client = backend_client
        self.gateway_client = gateway_client
        self.publisher = publisher


    async def create_session(
        self,
        owner_tg_id: int,
        business_name: str,
        working_hours_start: str,
        working_hours_end: str,
        weekend_days: list[int],
        plan: str,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
    ) -> OnboardingSessionResponse:
        """
        Создать новую онбординг сессию
        
        Первый шаг онбординга. Создаёт запись в БД со статусом CREATED
        после сбора всех данных от пользователя через Telegram бота.
        
        Args:
            owner_tg_id: Telegram ID владельца бизнеса
            business_name: Название бизнеса
            working_hours_start: Начало рабочего дня (HH:MM)
            working_hours_end: Конец рабочего дня (HH:MM)
            plan: Тарифный план (Base/Pro/Enterprise)
            
        Returns:
            OnboardingSessionResponse с UUID сессии и начальным статусом
        """
        user = await self.user_service.get_or_create_user(
            UserCreate(
                telegram_id=owner_tg_id,
                username=username,
                first_name=first_name,
                last_name=last_name,
            )
        )
        session_data = OnboardingSessionCreate(
            user_id=user.id,
            owner_tg_id=owner_tg_id,
            business_name=business_name,
            working_hours_start=working_hours_start,
            working_hours_end=working_hours_end,
            weekend_days=weekend_days,
            plan=plan,
            status=OnboardingStatus.CREATED
        )
        
        session = await self.repo.create(session_data)
        await self.repo.session.commit()
        return OnboardingSessionResponse.model_validate(session)

    async def get_user(self, telegram_id: int) -> User | None:
        """Получить постоянный аккаунт по числовому Telegram ID."""
        return await self.user_service.get_by_telegram_id(telegram_id)

    async def list_business_accounts(
        self,
        telegram_id: int,
    ) -> list[BusinessAccountResponse]:
        user = await self.user_service.get_by_telegram_id(telegram_id)
        if user is None:
            return []
        accounts = await self.business_account_service.list_for_owner(user.id)
        return [
            BusinessAccountResponse.model_validate(account)
            for account in accounts
        ]

    async def get_dashboard_summary(
        self,
        telegram_id: int,
    ) -> BusinessAccountDashboardResponse:
        result = await self.repo.get_dashboard_for_user(telegram_id)

        return BusinessAccountDashboardResponse(
            business_count=result[1],
            active_subscription_count=result[2],
            next_subscription_end=result[3],
        )

    async def get_session(self, session_id: UUID) -> OnboardingSessionResponse:
        """
        Получить онбординг сессию по ID
        
        Args:
            session_id: UUID онбординг сессии
            
        Returns:
            OnboardingSessionResponse с данными сессии
            
        Raises:
            OnboardingSessionNotFoundError: Если сессия не найдена
        """
        session = await self.repo.get_by_id(session_id)
        if not session:
            raise OnboardingSessionNotFoundError(
                f"Onboarding session {session_id} not found"
            )
        return OnboardingSessionResponse.model_validate(session)


    async def provision_business(
        self,
        onboarding_id: UUID,
        bot_token: str,
        *,
        bot_tg_id: int,
    ) -> None:
        """
        Провизионинг бизнеса и бота (оркестрация)
        
        Ключевой метод онбординга, который координирует создание ресурсов
        в нескольких сервисах. Выполняется после получения bot_token от пользователя.
        
         Последовательность действий:
            1. Обновить статус → CREATING_BUSINESS
            2. Создать Business в Main Backend (с идемпотентностью)
            3. Сохранить business_id в сессии
            4. Обновить статус → REGISTERING_BOT
            5. Зарегистрировать Bot в Gateway (валидация token + запуск runtime)
            6. Сохранить bot_tg_id в сессии
            7. Обновить статус → WAITING_PAYMENT
        
        Args:
            onboarding_id: UUID онбординг сессии
            bot_token: Telegram Bot Token от пользователя
            
        Raises:
            BackendServiceError: При ошибках создания Business
            GatewayServiceError: При ошибках регистрации Bot
            BusinessCreationError: При неожиданных ошибках создания Business
            BotRegistrationError: При неожиданных ошибках регистрации Bot
        """
        session = await self.repo.get_by_id(onboarding_id)
        if session is None:
            raise OnboardingSessionNotFoundError(
                f"Onboarding session {onboarding_id} not found"
            )

        plan, _ = await self._get_plan_for_session(session)
        if not plan.is_active:
            raise InvalidPlanError(f"Plan {session.plan!r} is no longer available")
        if plan.price < 0:
            raise InvalidPlanError(f"Plan {session.plan!r} has an invalid price")

        existing_bot_account = (
            await self.business_account_service.get_by_bot_tg_id(bot_tg_id)
        )
        if (
            existing_bot_account is not None
            and existing_bot_account.id != session.business_account_id
        ):
            raise BotAlreadyRegisteredError(
                "This Telegram bot is already linked to another business account"
            )

        if session.business_account_id:
            owner_user_id = session.user_id
            if owner_user_id is None:
                user = await self.user_service.get_by_telegram_id(session.owner_tg_id)
                if user is None:
                    raise OnboardingSessionNotFoundError(
                        f"User for onboarding session {onboarding_id} not found"
                    )
                owner_user_id = user.id
            account = await self.business_account_service.get_owned(
                session.business_account_id,
                owner_user_id,
            )
            if account is None:
                raise OnboardingOwnershipError(
                    "The business account linked to this onboarding belongs to another user"
                )
            if (
                account.main_backend_business_id != session.business_id
                or account.bot_tg_id != session.bot_id
            ):
                raise BusinessAccountConflictError(
                    "The linked business account does not match the onboarding resources"
                )
            await self._ensure_requested_plan_matches_active_subscription(
                account.id,
                owner_user_id,
                session.plan,
            )
            return

        # Обновить статус на CREATING_BUSINESS
        await self.repo.update_status(onboarding_id, OnboardingStatus.CREATING_BUSINESS)
        await self.repo.session.commit()

        # Создать Business в Main Backend
        try:
            async with self.backend_client as backend:
                business_response = await backend.create_business(
                    CreateBusinessRequest(
                        onboarding_id=str(onboarding_id),
                        owner_tg_id=session.owner_tg_id,
                        name=session.business_name,
                        working_hours_start=session.working_hours_start.strftime("%H:%M"),
                        working_hours_end=session.working_hours_end.strftime("%H:%M"),
                        break_start=None,
                        break_end=None,
                        weekend_days=session.weekend_days,
                        subscription_plan=plan.name,
                    )
                )
        except httpx.HTTPStatusError as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()  # Commit после fail
            logger.error(f"Backend service HTTP error: {e.response.status_code} - {e.response.text}")
            raise BackendServiceError(
                "Failed to create business in Main Backend",
                details={"status_code": e.response.status_code, "response": e.response.text}
            )
        except httpx.RequestError as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()  # Commit после fail
            logger.error(f"Backend service connection error: {e}")
            raise BackendServiceError("Unable to connect to Main Backend service")
        except Exception as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()  # Commit после fail
            logger.error(f"Unexpected error in create_business: {e}")
            raise BusinessCreationError(str(e))
        
        await self.repo.set_business_id(onboarding_id, business_response.business_id)
        
        await self.repo.update_status(onboarding_id, OnboardingStatus.REGISTERING_BOT)
        await self.repo.session.commit()  # Commit после обновления статуса

        # Зарегистрировать Bot в Gateway
        try:
            async with self.gateway_client as gateway:
                bot_response = await gateway.register_bot(
                    RegisterBotRequest(
                        bot_token=bot_token,
                        api_key=business_response.api_key,
                        owner_tg_id=session.owner_tg_id,
                        timezone_offset_hours=None,
                    )
                )
        except httpx.HTTPStatusError as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()  # Commit после fail
            logger.error(f"Gateway service HTTP error: {e.response.status_code} - {e.response.text}")
            try:
                gateway_error = e.response.json()
            except ValueError:
                gateway_error = {}
            if (
                e.response.status_code == 409
                and (
                    not isinstance(gateway_error, dict)
                    or gateway_error.get("error") in {
                        None,
                        "bot_already_registered",
                    }
                )
            ):
                raise BotAlreadyRegisteredError(
                    details={"status_code": e.response.status_code}
                ) from e
            raise GatewayServiceError(
                "Failed to register bot in Gateway",
                details={"status_code": e.response.status_code, "response": e.response.text}
            )
        

        except httpx.RequestError as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()  # Commit после fail
            logger.error(f"Gateway service connection error: {e}")
            raise GatewayServiceError("Unable to connect to Gateway service")
        except Exception as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()  # Commit после fail
            logger.error(f"Unexpected error in register_bot: {e}")
            raise BotRegistrationError(str(e))

        if bot_response.bot_tg_id != bot_tg_id:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()
            raise BotRegistrationError(
                "Gateway returned a bot ID that does not match Telegram getMe"
            )
        
        await self.repo.set_bot_id(onboarding_id, bot_response.bot_tg_id)

        owner = (
            await self.user_service.get_by_id(session.user_id)
            if session.user_id else None
        )
        if owner is None:
            owner = await self.user_service.get_or_create_user(
                UserCreate(telegram_id=session.owner_tg_id)
            )
            await self.repo.update(
                onboarding_id,
                OnboardingSessionUpdate(user_id=owner.id),
            )

        await self.repo.set_bot_id(onboarding_id, bot_response.bot_tg_id)
        await self.repo.session.commit()

        account = await self.business_account_service.get_or_create_provisioned(
            BusinessAccountCreate(
                owner_user_id=owner.id,
                main_backend_business_id=business_response.business_id,
                gateway_bot_id=bot_response.bot_tg_id,
                bot_tg_id=bot_response.bot_tg_id,
                bot_username=bot_response.bot_username,
                business_name=session.business_name,
                status="provisioning",
            )
        )
        await self.repo.set_business_account_id(onboarding_id, account.id)

        try:
            await self._ensure_requested_plan_matches_active_subscription(
                account.id,
                owner.id,
                session.plan,
            )
        except ActiveSubscriptionPlanConflictError:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()
            raise
        
        await self.repo.update_status(onboarding_id, OnboardingStatus.WAITING_PAYMENT)
        await self.repo.session.commit()

    async def _ensure_requested_plan_matches_active_subscription(
        self,
        account_id: UUID,
        owner_user_id: UUID,
        requested_plan: str,
    ) -> None:
        details = await self.business_account_service.get_details(
            account_id,
            owner_user_id,
        )
        if details is None:
            raise RuntimeError(
                f"Business account {account_id} disappeared while checking its subscription"
            )
        if details.subscription is None or details.subscription.status != "active":
            return
        if details.plan is None:
            raise RuntimeError(
                f"Active subscription for business account {account_id} has no plan"
            )

        requested_plan_key = requested_plan.strip().casefold()
        active_plan_keys = {
            details.plan.name.strip().casefold(),
            details.plan.code.strip().casefold(),
        }
        if requested_plan_key not in active_plan_keys:
            raise ActiveSubscriptionPlanConflictError(
                f"У бизнес-аккаунта уже активна подписка «{details.plan.name}». "
                f"Нельзя оформить тариф «{requested_plan}», пока действует текущая "
                "подписка. Выберите текущий тариф или дождитесь окончания подписки."
            )


    async def create_payment(
            self,
            onboarding_id: UUID,
            return_url: str,
            payment_type: str = "initial",
        ) -> PaymentResponse:
        """
        Создать платёж через настроенного платёжного провайдера
        
        Returns:
            dict: {payment_id, confirmation_url}
        """
        # Получить сессию для определения суммы по тарифу
        session = await self.repo.get_by_id(onboarding_id)
        if not session:
            raise OnboardingSessionNotFoundError(
                f"Onboarding session {onboarding_id} not found"
            )

        plan, duration_days = await self._get_plan_for_session(session)
        if not plan.is_active:
            raise InvalidPlanError(
                f"Plan {session.plan!r} is no longer available"
            )
        if plan.price < 0:
            raise InvalidPlanError(f"Plan {session.plan!r} has an invalid price")
        plan_price = plan.price

        if plan_price == Decimal("0"):
            if self.subscription_service is None:
                raise RuntimeError(
                    "SubscriptionService is required to create subscriptions"
                )
            if session.business_account_id is None:
                raise InvalidOnboardingStatusError(
                    "Cannot create a subscription before the business account is linked"
                )
            period_start = datetime.now(timezone.utc)
            period_end = period_start + timedelta(days=duration_days)
            existing_subscription = (
                await self.subscription_service.get_by_onboarding_id(onboarding_id)
            )
            if (
                existing_subscription is not None
                and existing_subscription.status == "active"
                and existing_subscription.current_period_end is not None
            ):
                period_start = (
                    existing_subscription.current_period_start or period_start
                )
                period_end = existing_subscription.current_period_end

            await self.activate(
                onboarding_id,
                subscription_period_end=period_end,
            )
            await self.ensure_onboarding_subscription(
                onboarding_id=onboarding_id,
                business_account_id=session.business_account_id,
                plan_id=plan.id,
                period_start=period_start,
                period_end=period_end,
            )
            await self.session.commit()

            return PaymentResponse(
                onboarding_id=onboarding_id,
                provider="free",
                provider_payment_id="free",
                payment_type=payment_type,
                amount=Decimal("0"),
                currency=plan.currency,
                status="paid"
            )
        
        if session.status == OnboardingStatus.CANCELED:
            active_payment = (
                await self.payment_service.payment_repo.get_latest_active(
                    onboarding_id
                )
            )
            if active_payment is not None:
                raise InvalidOnboardingStatusError(
                    "This onboarding session was canceled. Start a new session "
                    "instead of reusing its active payment link."
                )
            await self.repo.update_status(
                onboarding_id,
                OnboardingStatus.WAITING_PAYMENT,
            )
            await self.repo.session.commit()

        try:
            # Создать платёж
            payment = await self.payment_service.pay_subscription(
                onboarding_id=onboarding_id,
                user_id=session.user_id,
                amount=plan_price,
                currency=plan.currency,
                return_url=return_url,
                payment_type=payment_type,
            )

            if payment.status == "paid" and payment.provider_payment_id:
                await self.handle_payment_success(payment.provider_payment_id)
            
            return payment
        except httpx.ConnectError as exc:
            logger.error(f"Failed to create payment for onboarding {onboarding_id}: {exc}")
            raise PaymentServiceError("Payment service is unavailable") from exc
        

    async def cancel_session(
        self,
        session_id: UUID,
        owner_tg_id: int,
    ) -> OnboardingSession:
        onboarding = await self.repo.get_by_id(session_id)
        if onboarding is None:
            raise OnboardingSessionNotFoundError(
                f"Onboarding session {session_id} not found"
            )
        if onboarding.owner_tg_id != owner_tg_id:
            raise OnboardingOwnershipError()
        if onboarding.status == OnboardingStatus.COMPLETED:
            raise InvalidOnboardingStatusError(
                "A completed onboarding session cannot be canceled."
            )
        if await self.payment_service.payment_repo.has_paid_payment(session_id):
            raise InvalidOnboardingStatusError(
                "An onboarding session with a paid payment cannot be canceled."
            )
        if onboarding.status != OnboardingStatus.CANCELED:
            onboarding = await self.repo.update_status(
                session_id,
                OnboardingStatus.CANCELED,
            )
            await self.repo.session.commit()
        return onboarding


    async def cancel_payment(
        self,
        onboarding_id: UUID,
        owner_tg_id: int,
        provider_payment_id: str | None = None,
    ) -> Payment:
        """Cancel the active payment for an onboarding session."""
        try:
            onboarding = await self.repo.get_by_id(onboarding_id)
            if onboarding is None:
                raise OnboardingSessionNotFoundError(
                    f"Onboarding session {onboarding_id} not found"
                )
            if onboarding.owner_tg_id != owner_tg_id:
                raise OnboardingOwnershipError()

            if provider_payment_id is None:
                payment = await self.payment_service.payment_repo.get_latest_active(
                    onboarding_id
                )
                if payment is None:
                    payment = await self.payment_service.payment_repo.get_by_onboarding_id(
                        onboarding_id
                    )
                    if payment is None:
                        raise PaymentNotFoundError(
                            f"No payment found for onboarding session {onboarding_id}"
                        )
            else:
                payment = await self.payment_service.payment_repo.get_by_provider_payment_id(
                    provider_payment_id
                )
                if payment is None or payment.onboarding_id != onboarding_id:
                    raise PaymentNotFoundError(
                        f"Payment {provider_payment_id} not found for onboarding "
                        f"session {onboarding_id}"
                    )

            if payment.status not in {"paid", "canceled"}:
                if payment.provider_payment_id is None:
                    raise PaymentFailedError(
                        "Payment has not been created by the provider and cannot be cancelled"
                    )
                payment = await self.payment_service.payment_canceled(
                    payment.provider_payment_id,
                    onboarding_id,
                )
                if payment is None:
                    raise PaymentNotFoundError(
                        f"Payment not found for onboarding session {onboarding_id}"
                    )

            if payment.status == "canceled":
                await self._update_onboarding_after_payment_cancel(onboarding_id)
            if payment.provider_payment_id is None:
                raise PaymentFailedError(
                    "Payment has no provider ID and cannot be cancelled"
                )

            await self.session.commit()
            return payment
        except httpx.ConnectError as exc:
            logger.error(
                "Failed to cancel payment for onboarding session %s: %s",
                onboarding_id,
                exc,
            )
            raise PaymentServiceError("Payment service is unavailable") from exc

    async def _update_onboarding_after_payment_cancel(
        self,
        onboarding_id: UUID,
    ) -> None:
        latest_payment = (
            await self.payment_service.payment_repo.get_latest_paid_or_active(
                onboarding_id
            )
        )
        if latest_payment is not None:
            if latest_payment.status == "paid":
                return
            status = OnboardingStatus.WAITING_PAYMENT
        else:
            status = OnboardingStatus.CANCELED
        await self.repo.update_status(onboarding_id, status)


    async def handle_payment_success(self, provider_payment_id: str) -> Payment:
        """
        Обработать успешную оплату из webhook
        """
        payment = await self.payment_service.payment_repo.get_by_provider_payment_id(
            provider_payment_id
        )
        if payment is None:
            raise OnboardingSessionNotFoundError(
                f"Payment {provider_payment_id} was not found"
            )
        if payment.payment_type == "renewal":
            return await self._handle_renewal_payment_success(payment)

        try:
            payment = await self.payment_service.payment_success(provider_payment_id)
            if payment is None:
                raise OnboardingSessionNotFoundError(
                    f"Payment {provider_payment_id} was not found"
                )
        except httpx.ConnectError as exc:
            logger.error(f"Failed to verify payment {provider_payment_id}: {exc}")
            raise PaymentServiceError("Payment service is unavailable") from exc

        onboarding_id = payment.onboarding_id
        if onboarding_id is None:
            raise InvalidOnboardingStatusError(
                "Payment is not associated with an onboarding session"
            )

        onboarding_session = await self.repo.get_by_id(onboarding_id)
        if onboarding_session is None:
            raise OnboardingSessionNotFoundError(
                f"Onboarding session {onboarding_id} not found"
            )

        plan, duration_days = await self._get_plan_for_session(onboarding_session)
        if onboarding_session.business_account_id is None:
            raise InvalidOnboardingStatusError(
                "Cannot create a subscription before the business account is linked"
            )

        needs_activation = onboarding_session.status != OnboardingStatus.COMPLETED
        period_start = payment.paid_at or datetime.now(timezone.utc)
        if period_start.tzinfo is None:
            period_start = period_start.replace(tzinfo=timezone.utc)
        period_end = period_start + timedelta(days=duration_days)

        if needs_activation:
            try:
                await self.activate(
                    onboarding_id,
                    subscription_period_end=period_end,
                )
            except (BusinessActivationError, BotActivationError) as exc:
                self.session.add(
                    OutboxEvent(
                        event_type="onboarding.activation_failed",
                        aggregate_type="onboarding",
                        payload={
                            "event": "onboarding.activation_failed",
                            "onboarding_id": str(onboarding_id),
                            "type": "initial",
                            "owner_tg_id": str(onboarding_session.owner_tg_id),
                            "error_code": exc.error_code,
                            "error_message": str(exc),
                        },
                    )
                )
                await self.session.commit()
                raise

        if self.subscription_service is None:
            raise RuntimeError("SubscriptionService is required to process payments")

        subscription = await self.ensure_onboarding_subscription(
            onboarding_id=onboarding_session.id,
            business_account_id=onboarding_session.business_account_id,
            plan_id=plan.id,
            period_start=period_start,
            period_end=period_end,
        )
        payment.user_id = onboarding_session.user_id
        payment.business_account_id = onboarding_session.business_account_id
        payment.subscription_id = subscription.id

        if needs_activation:
            outbox_event = OutboxEvent(
                event_type="onboarding.completed",
                aggregate_type="onboarding",
                payload={
                    "event": "onboarding.completed",
                    "onboarding_id": str(onboarding_id),
                    "type": "initial",
                    "owner_tg_id": str(onboarding_session.owner_tg_id),
                    "business_account_id": str(onboarding_session.business_account_id),
                    "subscription_id": str(subscription.id),
                    "payment_id": str(payment.id),
                },
            )
            self.session.add(outbox_event)

        await self.session.commit()
        return payment
    

    async def ensure_onboarding_subscription(
        self,
        *,
        onboarding_id: UUID,
        business_account_id: UUID,
        plan_id: UUID,
        period_start: datetime,
        period_end: datetime,
    ) -> Subscription:
        if self.subscription_service is None:
            raise RuntimeError("SubscriptionService is required to create subscriptions")

        subscription = await self.subscription_service.get_by_onboarding_id(
            onboarding_id
        )
        if subscription is None:
            try:
                async with self.session.begin_nested():
                    subscription = await self.subscription_service.create(
                        business_account_id=business_account_id,
                        plan_id=plan_id,
                        onboarding_id=onboarding_id,
                    )
            except IntegrityError:
                subscription = await self.subscription_service.get_by_onboarding_id(
                    onboarding_id
                )
                if subscription is None:
                    raise
                if (
                    subscription.business_account_id != business_account_id
                    or subscription.plan_id != plan_id
                ):
                    raise InvalidOnboardingStatusError(
                        "Existing subscription conflicts with the onboarding data"
                    )

        if subscription.status != "active":
            subscription = await self.subscription_service.set_period(
                subscription.id,
                period_start,
                period_end,
            )
            if subscription is None:
                raise RuntimeError(
                    f"Subscription {subscription.id} disappeared while setting its period"
                )
        return subscription

    async def _handle_renewal_payment_success(self, payment: Payment) -> Payment:
        if (
            payment.subscription_id is None
            or payment.business_account_id is None
            or self.subscription_service is None
            or self.plan_service is None
        ):
            raise InvalidOnboardingStatusError(
                "Renewal payment is missing its subscription or business account"
            )

        subscription = await self.subscription_service.repository.get_by_id_for_update(
            payment.subscription_id
        )
        if (
            subscription is None
            or subscription.business_account_id != payment.business_account_id
        ):
            raise InvalidOnboardingStatusError(
                "Renewal payment does not match its business subscription"
            )

        business_account = await self.business_account_service.repository.get_by_id(
            payment.business_account_id
        )
        if (
            business_account is None
            or business_account.main_backend_business_id is None
            or business_account.bot_tg_id is None
        ):
            raise InvalidOnboardingStatusError(
                "Renewal payment is missing provisioned business or bot identifiers"
            )

        plan = await self.plan_service.get_by_id(subscription.plan_id)
        if plan is None or plan.duration_days is None or plan.duration_days <= 0:
            raise InvalidPlanError(
                f"Subscription {subscription.id} has no valid renewal plan"
            )

        now = datetime.now(timezone.utc)
        if payment.status != "paid":
            payment.status = "paid"
            payment.updated_at = now
        if payment.paid_at is None:
            payment.paid_at = now

        event = await self.subscription_service.apply_renewal(
            payment_id=payment.id,
            subscription_id=subscription.id,
            duration_days=plan.duration_days,
        )

        try:
            async with self.backend_client as backend:
                await backend.activate_business(
                    ActivateBusinessRequest(
                        business_id=business_account.main_backend_business_id,
                        subscription_plan=plan.name,
                        subscription_expires_at=event.period_end,
                    )
                )
        except Exception as exc:
            logger.exception(
                "Failed to synchronize renewed subscription %s with Main Backend",
                subscription.id,
            )
            raise BusinessActivationError(
                "Failed to update business access after subscription renewal"
            ) from exc

        try:
            async with self.gateway_client as gateway:
                result = await gateway.activate_bot(
                    ActivateBotRequest(bot_tg_id=business_account.bot_tg_id)
                )
            if not result.success:
                raise BotActivationError(
                    result.message or "Gateway did not activate the bot"
                )
        except BotActivationError:
            raise
        except Exception as exc:
            logger.exception(
                "Failed to activate Telegram bot %s after subscription renewal",
                business_account.bot_tg_id,
            )
            raise BotActivationError(
                "Failed to activate Telegram bot after subscription renewal"
            ) from exc

        payment.business_account_id = business_account.id
        payment.subscription_id = subscription.id
        owner = await self.user_service.get_by_id(business_account.owner_user_id)
        if owner is None:
            raise OnboardingSessionNotFoundError(
                f"User {business_account.owner_user_id} for business account "
                f"{business_account.id} was not found"
            )
        logger.info(
            "Renewal payment %s applied; subscription %s now expires at %s",
            payment.id,
            subscription.id,
            event.period_end,
        )

        outbox_event = OutboxEvent(
            event_type="subscription.renewed",
            aggregate_type="subscription",
            payload={
                "event": "subscription.renewed",
                "type": "renewal",
                "subscription_id": str(subscription.id),
                "business_account_id": str(business_account.id),
                "owner_tg_id": str(owner.telegram_id),
                "payment_id": str(payment.id),
                "period_start": event.period_start.isoformat(),
                "period_end": event.period_end.isoformat(),
            },
        )
        self.session.add(outbox_event)
        await self.session.commit()

        return payment

    async def _get_plan_for_session(
        self,
        onboarding_session: OnboardingSession,
    ) -> tuple[Plan, int]:
        if self.plan_service is None:
            raise RuntimeError("PlanService is required to process payments")

        plan = await self.plan_service.get_by_identifier(onboarding_session.plan)
        if plan is None:
            raise InvalidPlanError(
                f"Plan {onboarding_session.plan!r} is not configured"
            )
        duration_days = plan.duration_days
        if duration_days is None or duration_days <= 0:
            raise InvalidPlanError(
                f"Plan {onboarding_session.plan!r} has no valid duration"
            )
        return plan, duration_days


    async def handle_payment_canceled(self, provider_payment_id: str) -> Payment | None:
        """
        Обработать отмененную оплату из webhook
        """
        try:
            payment, changed = await self.payment_service.record_payment_canceled(
                provider_payment_id
            )

            if payment is None:
                logger.warning(f"Payment {provider_payment_id} not found")
                return

            if not changed:
                return payment

            if payment.payment_type == "renewal":
                return payment

            if payment.onboarding_id is None:
                raise InvalidOnboardingStatusError(
                    "Canceled payment is not associated with an onboarding session"
                )

            await self._update_onboarding_after_payment_cancel(payment.onboarding_id)
        except httpx.ConnectError as exc:
            logger.error(f"Failed to handle canceled payment {provider_payment_id}: {exc}")
            raise PaymentServiceError("Payment service is unavailable") from exc

        onboarding_session = await self.repo.get_by_id(payment.onboarding_id)
        if onboarding_session is None:
            raise OnboardingSessionNotFoundError(
                f"Onboarding session {payment.onboarding_id} not found"
            )

        # Создать event в очереди событий
        outbox_event = OutboxEvent(
            event_type="onboarding.canceled",
            aggregate_type="onboarding",
            payload={
                "event": "onboarding.canceled",
                "onboarding_id": str(payment.onboarding_id),
                "type": "initial",
                "owner_tg_id": str(onboarding_session.owner_tg_id),
                "payment_id": str(payment.id),
            },
        )
        self.session.add(outbox_event)
        self.session.commit()

        return payment


    async def activate(
        self,
        onboarding_id: UUID,
        *,
        check_business_status: bool = False,
        subscription_period_end: datetime | None = None,
    ) -> dict:
        """
        Активация после успешной оплаты
        
        1. Обновить статус на ACTIVATING
        2. Активировать Business через BackendClient
        3. Активировать Bot через GatewayClient
        4. Создать Subscription
        5. Обновить статус на COMPLETED

        При retry можно проверить фактический статус бизнеса и пропустить
        уже завершённую активацию Main Backend.
        """
        session = await self.repo.get_by_id(onboarding_id)
        if not session:
            raise OnboardingSessionNotFoundError(f"Session {onboarding_id} not found")

        plan, duration_days = await self._get_plan_for_session(session)
        if subscription_period_end is None:
            subscription_period_end = datetime.now(timezone.utc) + timedelta(
                days=duration_days
            )

        await self.repo.update_status(onboarding_id, OnboardingStatus.ACTIVATING)
        await self.repo.session.commit()
        
        # Активировать Business
        try:
            async with self.backend_client as backend:
                business_is_active = False
                if check_business_status:
                    business_status = await backend.get_business_status(
                        session.business_id
                    )
                    business_is_active = business_status.status == "active"

                if business_is_active:
                    logger.info(
                        "Business %s was already active for onboarding %s",
                        session.business_id,
                        onboarding_id,
                    )
                else:
                    await backend.activate_business(
                        ActivateBusinessRequest(
                            business_id=session.business_id,
                            subscription_plan=plan.name,
                            subscription_expires_at=subscription_period_end,
                        )
                    )
                    logger.info(
                        "Business %s activated successfully for onboarding %s",
                        session.business_id,
                        onboarding_id,
                    )
        except httpx.HTTPStatusError as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()
            logger.error(f"Failed to activate business: {e.response.status_code} - {e.response.text}")
            raise BusinessActivationError(
                "Failed to activate business",
                details={"status_code": e.response.status_code}
            )
        except Exception as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()  
            logger.error(f"Unexpected error in activate_business: {e}")
            raise BusinessActivationError(str(e))

        # Активировать Bot
        try:
            async with self.gateway_client as gateway:
                activation_result = await gateway.activate_bot(
                    ActivateBotRequest(
                        bot_tg_id=session.bot_id
                    )
                )
            if not activation_result.success:
                raise BotActivationError(
                    activation_result.message or "Gateway did not activate the bot"
                )
            logger.info(f"Bot {session.bot_id} activated successfully for onboarding {onboarding_id}")
        except httpx.HTTPStatusError as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()
            logger.error(f"Failed to activate bot: {e.response.status_code} - {e.response.text}")
            raise BotActivationError(
                "Failed to activate bot",
                details={"status_code": e.response.status_code}
            )
        except BotActivationError:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()
            raise
        except Exception as e:
            await self.repo.fail(onboarding_id)
            await self.repo.session.commit()
            logger.error(f"Unexpected error in activate_bot: {e}")
            raise BotActivationError(str(e))

        # Обновляем статус бизнес-аккаунта на "active" в нашей базе данных
        await self.business_account_service.update(
            session.business_account_id,
            session.user_id,
            data=BusinessAccountUpdate(status="active")
        )
        
        await self.repo.complete(onboarding_id)
        await self.repo.session.commit()
        logger.info(f"Onboarding {onboarding_id} completed successfully")
        return {"ok": True, "message": "Business and bot are activated"}
        

    async def retry(self, onboarding_id: UUID, return_url: str) -> None:
        """
        Повторить failed операцию
        
        Используется для восстановления после ошибок на этапах:
            - Создания платежа (WAITING_PAYMENT)
            - Активации бизнеса и бота (ACTIVATING)
        
        Args:
            onboarding_id: UUID онбординг сессии
        
        Raises:
            InvalidOnboardingStatusError: Если статус не FAILED
            OnboardingSessionNotFoundError: Если сессия не найдена
        """
        session = await self.repo.get_by_id(onboarding_id)
        
        if not session:
            raise OnboardingSessionNotFoundError(f"Session {onboarding_id} not found")
        
        if session.status != OnboardingStatus.FAILED:
            raise InvalidOnboardingStatusError(
                f"Can only retry FAILED sessions, current status: {session.status}"
            )
        
        logger.info(f"Retrying onboarding session {onboarding_id}")
        
        payment_is_paid = await self.payment_service.payment_repo.has_paid_payment(
            onboarding_id
        )
        resources_are_ready = (
            session.business_id is not None and session.bot_id is not None
        )

        if payment_is_paid:
            if not resources_are_ready:
                raise InvalidOnboardingStatusError(
                    "Payment is already paid, but business or bot provisioning is incomplete"
                )

            logger.info("Retrying activation for paid onboarding %s", onboarding_id)
            await self.activate(onboarding_id, check_business_status=True)
            return

        if resources_are_ready:
            logger.info("Retrying payment creation for %s", onboarding_id)
            await self.create_payment(
                onboarding_id=onboarding_id,
                return_url=return_url,
            )
            return

        raise InvalidOnboardingStatusError(
            "Cannot retry provisioning without bot_token. User must restart onboarding."
        )


    async def fail_session(self, onboarding_id: UUID, reason: str = None) -> None:
        """Пометить сессию как FAILED"""
        await self.repo.fail(onboarding_id)


    async def renew_subscription(
        self,
        business_account_id: UUID,
        owner_user_id: UUID,
        return_url: str,
        idempotency_key: str,
    ) -> PaymentResponse:
        """
        Продлить подписку для существующего бизнес-аккаунта.
        
        Args:
            business_account_id: UUID бизнес-аккаунта
            owner_user_id: UUID пользователя, являющегося владельцем аккаунта
            return_url: URL для возврата после оплаты
            
        Returns:
            PaymentResponse с данными платежа
            
        Raises:
            OnboardingOwnershipError: Если бизнес-аккаунт принадлежит другому пользователю
            InvalidOnboardingStatusError: Если у бизнес-аккаунта нет подписки для продления
            PaymentServiceError: Если сервис платежей недоступен

        Повтор запроса с тем же idempotency key возвращает ту же попытку оплаты.
        Для нового действия продления клиент должен прислать новый ключ.
        """

        business_account = await self.business_account_service.get_owned(
            business_account_id,
            owner_user_id,
        )
        if not business_account:
            raise OnboardingOwnershipError(
                "The business account does not belong to the user"
            )

        if self.subscription_service is None:
            raise RuntimeError(
                "SubscriptionService is required to renew subscriptions"
            )
        subscription = await self.subscription_service.get_renewable_for_business(
            business_account_id
        )
        if subscription is None:
            raise InvalidOnboardingStatusError(
                "Business account has no active or expired subscription to renew"
            )
        if self.plan_service is None:
            raise RuntimeError("PlanService is required to renew subscriptions")
        plan = await self.plan_service.get_by_id(subscription.plan_id)
        if plan is None or plan.duration_days is None or plan.duration_days <= 0:
            raise InvalidPlanError(
                f"Subscription {subscription.id} has no valid renewal plan"
            )
        if plan.price <= 0:
            raise InvalidOnboardingStatusError(
                "A free plan does not require a renewal payment"
            )

        payment = await self.payment_service.pay_subscription(
            onboarding_id=None,
            user_id=owner_user_id,
            business_account_id=business_account_id,
            subscription_id=subscription.id,
            amount=plan.price,
            currency=plan.currency,
            return_url=return_url,
            payment_type="renewal",
            idempotency_key=idempotency_key,
        )
        if payment.status == "paid" and payment.provider_payment_id:
            await self.handle_payment_success(payment.provider_payment_id)
        return payment