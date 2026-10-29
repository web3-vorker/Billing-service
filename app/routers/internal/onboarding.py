"""Internal API эндпоинты для онбординга"""
import secrets
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Header, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_session
from app.repositories.onboarding import OnboardingRepository
from app.repositories.payment import PaymentRepository
from app.repositories.plan import PlanRepository
from app.repositories.subscription import SubscriptionRepository
from app.repositories.business_account import BusinessAccountRepository
from app.repositories.user import UserRepository
from app.services.subscription import SubscriptionService
from app.schemas.business_account import (
    BusinessAccountDashboardResponse,
    BusinessAccountDetailsResponse,
    BusinessAccountListResponse,
)
from app.services.business_account import BusinessAccountService
from app.services.payment import PaymentService
from app.services.plan import PlanService
from app.services.user import UserService
from app.redis.events import OnboardingEventPublisher
from app.services.onboarding import OnboardingService
from app.clients.payment.factory import get_payment_client
from app.clients.backend import BackendClient
from app.clients.gateway import GatewayClient
from app.redis.rate_limiter import rate_limiter
from app.schemas.onboarding import (
    OnboardingProvisionRequest,
    OnboardingSessionRequest,
    OnboardingSessionResponse,
)
from app.schemas.plan import PlanResponse
from app.schemas.user import UserCreate, UserProfileRequest, UserResponse
from app.schemas.payment import (
    CancelOnboardingPaymentRequest,
    CancelResponse,
    CreateOnboardingPaymentRequest,
    PaymentResponse,
)
from app.config.onboarding_config import config


onboarding_router = APIRouter(
    prefix="/internal/onboarding",
    tags=["Internal Onboarding"]
)

def verify_onboarding_service_key(
    x_billing_service_key: str = Header(..., alias="X-Billing-Service-Key"),
) -> None:
    if not config.billing_service_key or not secrets.compare_digest(
        x_billing_service_key,
        config.billing_service_key,
    ):
        raise HTTPException(status_code=401, detail="Invalid billing service key")


def get_payment_service(
    session: AsyncSession = Depends(get_session),
) -> PaymentService:
    return PaymentService(PaymentRepository(session), get_payment_client())


@onboarding_router.post(
    "/users",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(10, 60, "get_or_create_user")),
    ],
)
async def get_or_create_user(
    data: UserProfileRequest,
    x_tg_id: int = Header(..., alias="X-TG-ID"),
    session: AsyncSession = Depends(get_session),
) -> UserResponse:
    """Получить пользователя Telegram или создать его, обновив переданный профиль."""
    service = UserService(session, UserRepository(session))
    user = await service.get_or_create_user(
        UserCreate(
            telegram_id=x_tg_id,
            username=data.username,
            first_name=data.first_name,
            last_name=data.last_name,
        )
    )
    await session.commit()
    return UserResponse.model_validate(user)


def get_onboarding_service(
    session: AsyncSession = Depends(get_session)
) -> OnboardingService:
    """Dependency для создания OnboardingService"""
    publisher = OnboardingEventPublisher()
    
    onboarding_repo = OnboardingRepository(session)
    payment_repo = PaymentRepository(session)
    subscription_repo = SubscriptionRepository(session)
    plan_repo = PlanRepository(session)
    user_service = UserService(session, UserRepository(session))
    business_account_service = BusinessAccountService(
        BusinessAccountRepository(session),
        subscription_repo,
        plan_repo,
    )
    payment_service = PaymentService(payment_repo, get_payment_client())
    subscription_service = SubscriptionService(subscription_repo)
    plan_service = PlanService(plan_repo)
    backend_client = BackendClient()
    gateway_client = GatewayClient()
    
    return OnboardingService(
        repo=onboarding_repo,
        payment_service=payment_service,
        user_service=user_service,
        business_account_service=business_account_service,
        subscription_service=subscription_service,
        plan_service=plan_service,
        session=session,
        backend_client=backend_client,
        gateway_client=gateway_client,
        publisher=publisher
    )


def get_plan_service(
    session: AsyncSession = Depends(get_session)
) -> PlanService:
    """Dependency для создания PlanService"""
    plan_repository = PlanRepository(session)
    return PlanService(plan_repository)


def get_business_account_service(
    session: AsyncSession = Depends(get_session),
) -> BusinessAccountService:
    return BusinessAccountService(
        BusinessAccountRepository(session),
        SubscriptionRepository(session),
        PlanRepository(session),
    )


@onboarding_router.get(
    "/business-accounts",
    response_model=BusinessAccountListResponse,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(10, 60, "list_business_accounts")),
    ],
)
async def list_business_accounts(
    x_tg_id: int = Header(..., alias="X-TG-ID"),
    service: OnboardingService = Depends(get_onboarding_service),
) -> BusinessAccountListResponse:
    """Список бизнес-аккаунтов текущего Telegram-пользователя."""
    return BusinessAccountListResponse(
        business_accounts=await service.list_business_accounts(x_tg_id)
    )


@onboarding_router.get(
    "/business-accounts/dashboard",
    response_model=BusinessAccountDashboardResponse,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(10, 60, "get_business_account_dashboard")),
    ],
)
async def get_business_account_dashboard(
    x_tg_id: int = Header(..., alias="X-TG-ID"),
    service: OnboardingService = Depends(get_onboarding_service),
) -> BusinessAccountDashboardResponse:
    """Краткая статистика бизнесов и действующих подписок владельца."""
    return await service.get_dashboard_summary(x_tg_id)


@onboarding_router.get(
    "/business-accounts/payments",
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(10, 60, "get_business_account_payments_history")),
    ],
)
async def get_business_account_payments_history(
    business_account_id: UUID,
    x_tg_id: int = Header(..., alias="X-TG-ID"),
    offset: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=10),
    session: AsyncSession = Depends(get_session),
    payment_service: PaymentService = Depends(get_payment_service),
) -> dict:
    """Получить историю платежей для бизнес-аккаунта"""
    owner = await UserRepository(session).get_by_telegram_id(x_tg_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="Business account not found")

    account = await BusinessAccountRepository(session).get_owned(
        business_account_id,
        owner.id,
    )
    if account is None:
        raise HTTPException(status_code=404, detail="Business account not found")

    payments = await payment_service.get_business_account_payments(
        owner.id,
        account.id,
        offset=offset,
        limit=limit,
    )
    return {
        "success": True,
        "payments": payments,
    }


@onboarding_router.get(
    "/business-accounts/{account_id}",
    response_model=BusinessAccountDetailsResponse,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(10, 60, "get_business_account_details")),
    ],
)
async def get_business_account_details(
    account_id: UUID,
    x_tg_id: int = Header(..., alias="X-TG-ID"),
    session: AsyncSession = Depends(get_session),
    service: BusinessAccountService = Depends(get_business_account_service),
) -> BusinessAccountDetailsResponse:
    """Получить подробные данные бизнес-аккаунта текущего Telegram-пользователя."""
    owner = await UserRepository(session).get_by_telegram_id(x_tg_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="Business account not found")

    details = await service.get_details(account_id, owner.id)
    if details is None:
        raise HTTPException(status_code=404, detail="Business account not found")
    return details


@onboarding_router.post(
    "/sessions",
    response_model=OnboardingSessionResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(5, 60, "create_onboarding_session")),
    ],
)
async def create_onboarding_session(
    data: OnboardingSessionRequest,
    service: OnboardingService = Depends(get_onboarding_service)
) -> OnboardingSessionResponse:
    """
    Создать новую онбординг сессию
    
    Вызывается из Telegram бота после сбора всех данных
    """
    return await service.create_session(
        owner_tg_id=data.owner_tg_id,
        business_name=data.business_name,
        working_hours_start=str(data.working_hours_start),
        working_hours_end=str(data.working_hours_end),
        weekend_days=data.weekend_days,
        plan=data.plan,
        username=data.username,
        first_name=data.first_name,
        last_name=data.last_name,
    )


@onboarding_router.get(
    "/sessions/{session_id}",
    response_model=OnboardingSessionResponse,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(10, 60, "get_onboarding_session")),
    ]
)
async def get_onboarding_session(
    session_id: UUID,
    service: OnboardingService = Depends(get_onboarding_service)
) -> OnboardingSessionResponse:
    """Получить онбординг сессию по ID"""
    return await service.get_session(session_id)


@onboarding_router.post(
    "/sessions/{session_id}/provision",
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(5, 60, "provision_business")),
    ]
)
async def provision_business(
    session_id: UUID,
    data: OnboardingProvisionRequest,
    service: OnboardingService = Depends(get_onboarding_service)
) -> dict:
    """
    Провизионинг бизнеса и бота
    
    1. Создать Business в Main Backend
    2. Зарегистрировать Bot в Gateway
    3. Обновить статус на WAITING_PAYMENT
    
    Вызывается из Telegram бота после получения bot_token
    """
    await service.provision_business(
        session_id,
        data.bot_token.get_secret_value(),
        bot_tg_id=data.bot_tg_id,
    )
    return {
        "success": True,
        "message": "Business and bot provisioned successfully",
        "onboarding_id": str(session_id)
    }


@onboarding_router.post(
    "/sessions/{session_id}/payment",
    response_model=PaymentResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(5, 60, "create_onboarding_payment")),
    ],
)
async def create_onboarding_payment(
    session_id: UUID,
    data: CreateOnboardingPaymentRequest,
    service: OnboardingService = Depends(get_onboarding_service),
) -> PaymentResponse:
    """Создать или вернуть активную попытку оплаты onboarding-сессии."""
    return await service.create_payment(
        onboarding_id=session_id,
        return_url=str(data.return_url),
    )


@onboarding_router.post(
    "/sessions/{session_id}/payment/cancel",
    response_model=CancelResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(5, 60, "cancel_onboarding_payment")),
    ],
)
async def cancel_onboarding_payment(
    session_id: UUID,
    data: CancelOnboardingPaymentRequest,
    x_tg_id: int = Header(..., alias="X-TG-ID"),
    service: OnboardingService = Depends(get_onboarding_service),
) -> CancelResponse:
    """Отменить оплату onboarding-сессии."""
    payment = await service.cancel_payment(
        onboarding_id=session_id,
        owner_tg_id=x_tg_id,
        provider_payment_id=data.provider_payment_id,
    )
    return CancelResponse(
        provider_payment_id=payment.provider_payment_id,
        status=payment.status,
        cancelled=payment.status == "canceled",
    )


@onboarding_router.post(
    "/sessions/{session_id}/cancel",
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(5, 60, "cancel_onboarding_session")),
    ],
)
async def cancel_onboarding_session(
    session_id: UUID,
    x_tg_id: int = Header(..., alias="X-TG-ID"),
    service: OnboardingService = Depends(get_onboarding_service),
) -> dict:
    """Mark an onboarding session as canceled without changing payment status."""
    onboarding = await service.cancel_session(
        session_id=session_id,
        owner_tg_id=x_tg_id,
    )
    return {
        "success": True,
        "onboarding_id": str(onboarding.id),
        "status": onboarding.status,
    }

@onboarding_router.post(
    "/sessions/{session_id}/activate",
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(5, 60, "activate_business")),
    ]
)
async def activate_business(
    session_id: UUID,
    service: OnboardingService = Depends(get_onboarding_service)
) -> dict:
    """
    Активировать бизнес и бота после успешной оплаты
    
    1. Активировать Business в Main Backend
    2. Создать Subscription
    3. Обновить статус на COMPLETED
    
    Вызывается после успешной оплаты (из webhook handler)
    """
    await service.activate(session_id)
    return {
        "success": True,
        "message": "Business activated successfully",
        "onboarding_id": str(session_id)
    }


@onboarding_router.post(
    "/sessions/{session_id}/retry",
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(3, 60, "retry_onboarding")),
    ]
)
async def retry_onboarding(
    session_id: UUID,
    return_url: str,
    service: OnboardingService = Depends(get_onboarding_service)
) -> dict:
    """
    Повторить failed операцию
    
    Используется для ручного восстановления после ошибок
    """
    await service.retry(session_id, return_url)
    return {
        "success": True,
        "message": "Retry initiated",
        "onboarding_id": str(session_id)
    }


@onboarding_router.post(
    "/sessions/{session_id}/fail",
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(5, 60, "fail_onboarding_session")),
    ]
)
async def fail_onboarding_session(
    session_id: UUID,
    reason: str | None = None,
    service: OnboardingService = Depends(get_onboarding_service)
) -> dict:
    """
    Пометить онбординг сессию как FAILED
    
    Используется для явного маркирования неудачных сессий
    """
    await service.fail_session(session_id, reason)
    return {
        "success": True,
        "message": "Session marked as failed",
        "onboarding_id": str(session_id)
    }


@onboarding_router.get(
    "/plans",
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(10, 60, "get_plans")),
    ]
)
async def get_subscription_plans(
    plan_service: PlanService = Depends(get_plan_service)
) -> dict:
    """Получить список доступных тарифных планов"""
    plans = await plan_service.list_active()
    return {
        "success": True,
        "plans": [PlanResponse.model_validate(plan) for plan in plans],
    }


@onboarding_router.get(
    "/payments",
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(10, 60, "get_payments_history")),
    ]
)
async def get_payments_history(
    x_tg_id: int = Header(..., alias="X-TG-ID"),
    offset: int = Query(0, ge=0),
    limit: int = Query(10, ge=1, le=10),
    session: AsyncSession = Depends(get_session),
    payment_service: PaymentService = Depends(get_payment_service),
) -> dict:
    """Получить историю платежей для пользователя"""
    owner = await UserRepository(session).get_by_telegram_id(x_tg_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="User not found")

    payments = await payment_service.get_payments_history(
        owner.id,
        offset=offset,
        limit=limit
    )
    return {
        "success": True,
        "payments": payments,
    }


@onboarding_router.post(
    "/renew-subscription",
    status_code=status.HTTP_200_OK,
    dependencies=[
        Depends(verify_onboarding_service_key),
        Depends(rate_limiter(5, 60, "renew_subscription")),
    ]
)
async def renew_subscription(
    business_account_id: UUID,
    return_url: str,
    x_tg_id: int = Header(..., alias="X-TG-ID"),
    idempotency_key: str = Header(
        ...,
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
    ),
    session: AsyncSession = Depends(get_session),
    service: OnboardingService = Depends(get_onboarding_service)
) -> dict:
    """
    Продлить подписку для существующего бизнес-аккаунта.

    Повторы одного пользовательского действия должны передавать тот же
    Idempotency-Key; для нового продления используется новый ключ.
    """
    owner = await UserRepository(session).get_by_telegram_id(x_tg_id)
    if owner is None:
        raise HTTPException(status_code=404, detail="Business account not found")

    payment_response = await service.renew_subscription(
        business_account_id=business_account_id,
        owner_user_id=owner.id,
        return_url=return_url,
        idempotency_key=idempotency_key,
    )
    return {
        "success": True,
        "payment_response": payment_response
    }