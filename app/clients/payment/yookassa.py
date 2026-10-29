"""YooKassa Client для работы с платёжным API"""
import asyncio
from decimal import Decimal
from typing import Optional, Callable, Any
from functools import wraps
from yookassa import Configuration, Payment, Refund
from yookassa.domain.exceptions import (
    ApiError,
    BadRequestError,
    ForbiddenError,
    NotFoundError,
    ResponseProcessingError,
    TooManyRequestsError,
    UnauthorizedError,
)

from app.config.onboarding_config import config
from app.utils.retry_deco import retry_on_exception
from app.exceptions.payment_exceptions import (
    YooKassaError,
    YooKassaAPIError,
    YooKassaAuthError,
    YooKassaValidationError,
    YooKassaRateLimitError,
    YooKassaServiceUnavailable,
)
from app.schemas.payment import (
    ChargeResponse,
    PaymentStatusResponse,
    RefundResponse,
    CancelResponse,
    CreateSubscriptionResponse,
)
from app.utils.logger import logger


def normalize_yookassa_status(status: str, paid: bool = False) -> str:
    if paid or status == "succeeded":
        return "paid"
    if status == "canceled":
        return "canceled"
    return "pending"


def handle_yookassa_exceptions(func: Callable) -> Callable:
    """
    Декоратор для обработки исключений YooKassa SDK
    
    Преобразует исключения SDK в наши кастомные исключения
    для унифицированной обработки на верхнем уровне.
    """
    @wraps(func)
    async def wrapper(*args, **kwargs) -> Any:
        try:
            return await func(*args, **kwargs)

        except UnauthorizedError as e:
            logger.error(f"YooKassa authentication failed: {e}")
            raise YooKassaAuthError("Invalid YooKassa credentials") from e
            
        except ForbiddenError as e:
            logger.error(f"YooKassa forbidden error: {e}")
            raise YooKassaAuthError("Access forbidden by YooKassa") from e
            
        except BadRequestError as e:
            logger.error(f"YooKassa bad request: {e}")
            raise YooKassaValidationError(f"Invalid parameters: {e}") from e
            
        except NotFoundError as e:
            logger.error(f"YooKassa resource not found: {e}")
            raise YooKassaValidationError(f"Resource not found: {e}") from e

        except ConnectionError as e:
            logger.error(f"YooKassa connection error: {e}")
            raise YooKassaServiceUnavailable("Service temporarily unavailable") from e
            
        except TooManyRequestsError as e:
            logger.warning(f"YooKassa rate limit exceeded: {e}")
            raise YooKassaRateLimitError("Rate limit exceeded") from e
            
        except ResponseProcessingError as e:
            logger.error(f"YooKassa response processing error: {e}")
            raise YooKassaServiceUnavailable("Service temporarily unavailable") from e
            
        except ApiError as e:
            logger.error(f"YooKassa API error: {e}")
            raise YooKassaAPIError(500, str(e)) from e
            
        except Exception as e:
            logger.error(f"Unexpected error in {func.__name__}: {e}")
            raise YooKassaError(f"Unexpected error: {e}") from e
    
    return wrapper


class YooKassaClient:
    """
    Client для работы с YooKassa API
    
    Использует официальную SDK YooKassa для Python.
    Поддерживает retry логику через декоратор для временных ошибок.
    
    Обработка ошибок через wrapper-декоратор:
        - SDK исключения → кастомные исключения
        - Retry для временных ошибок (429, 5xx)
        - Логирование всех ошибок
    """

    provider_name = "yookassa"
    
    def __init__(self):
        """Инициализация YooKassa клиента"""
        # Инициализация Configuration из config
        if not config.yookassa_shop_id or not config.yookassa_secret_key:
            raise YooKassaError("YOOKASSA_SHOP_ID and YOOKASSA_SECRET_KEY must be set")
        
        Configuration.account_id = config.yookassa_shop_id
        Configuration.secret_key = config.yookassa_secret_key

    @retry_on_exception(attempts=3, base_delay=1.0, backoff_factor=2.0)
    @handle_yookassa_exceptions
    async def charge(
        self,
        amount: Decimal,
        currency: str,
        idempotency_key: str,
        return_url: str,
        description: Optional[str] = None,
        metadata: Optional[dict] = None,
    ) -> ChargeResponse:
        """Создать платёж и списать средства"""
        payment = await asyncio.to_thread(
            Payment.create,
            params={
                "amount": {
                    "value": str(amount),
                    "currency": currency
                },
                "confirmation": {
                    "type": "redirect",
                    "return_url": return_url
                },
                "capture": True,
                "description": description or f"Onboarding payment {idempotency_key}",
                "metadata": metadata or {"payment_attempt_id": idempotency_key}
            },
            idempotency_key=idempotency_key,
        )
        
        logger.info(f"Payment created: {payment.id}, status: {payment.status}")

        return ChargeResponse(
            provider_payment_id=payment.id,
            status=normalize_yookassa_status(payment.status, payment.paid),
            confirmation_url=(
                payment.confirmation.confirmation_url
                if payment.confirmation
                else None
            ),
        )

    @retry_on_exception(attempts=3, base_delay=1.0, backoff_factor=2.0)
    @handle_yookassa_exceptions
    async def cancel(
        self,
        provider_payment_id: str,
        idempotency_key: str,
    ) -> CancelResponse:
        """Отменить незавершённый платёж."""
        try:
            payment = await asyncio.to_thread(
                Payment.find_one, provider_payment_id
            )
        except BadRequestError:
            logger.exception(
                "YooKassa rejected payment lookup before cancellation "
                "(payment_id=%s, shop_id=%s)",
                provider_payment_id,
                config.yookassa_shop_id,
            )
            raise
        if payment is None:
            raise YooKassaError(
                f"Payment with ID {provider_payment_id} was not found in YooKassa"
            )

        if payment.status == "pending":
            logger.info(
                "YooKassa payment is still pending and cannot be canceled "
                "(payment_id=%s)",
                provider_payment_id,
            )
            return CancelResponse(
                provider_payment_id=provider_payment_id,
                status="pending",
                cancelled=False,
            )
        if payment.status == "succeeded" or payment.paid:
            return CancelResponse(
                provider_payment_id=provider_payment_id,
                status="paid",
                cancelled=False,
            )
        if payment.status == "canceled":
            return CancelResponse(
                provider_payment_id=provider_payment_id,
                status="canceled",
                cancelled=True,
            )

        try:
            response = await asyncio.to_thread(
                Payment.cancel, provider_payment_id, idempotency_key
            )
        except BadRequestError:
            logger.exception(
                "YooKassa rejected cancellation after payment lookup "
                "(payment_id=%s, payment_status=%s, shop_id=%s)",
                provider_payment_id,
                getattr(payment, "status", "unknown"),
                config.yookassa_shop_id,
            )
            raise

        logger.info(
            "YooKassa cancellation response received "
            "(payment_id=%s, status=%s)",
            provider_payment_id,
            response.status,
        )

        return CancelResponse(
            provider_payment_id=response.id,
            status=normalize_yookassa_status(response.status, response.paid),
            cancelled=normalize_yookassa_status(response.status, response.paid) == "canceled",
        )


    @retry_on_exception(attempts=3, base_delay=1.0, backoff_factor=2.0)
    @handle_yookassa_exceptions
    async def get_payment_status(
        self,
        payment_id: str | None = None,
        idempotency_key: str | None = None
    ) -> PaymentStatusResponse:
        """Получить статус платежа"""
        if not payment_id and not idempotency_key:
            raise YooKassaValidationError("Either payment_id or idempotency_key must be provided")
        
        if payment_id:
            payment = await asyncio.to_thread(Payment.find_one, payment_id)
        else:
            payments_list = await asyncio.to_thread(
                Payment.list, {"limit": 1}
            )
            payment = None
            for p in payments_list.items:
                if p.metadata and idempotency_key in {
                    p.metadata.get("onboarding_id"),
                    p.metadata.get("payment_attempt_id"),
                }:
                    payment = p
                    break
            
            if not payment:
                raise NotFoundError(f"Payment with idempotency_key {idempotency_key} not found")
        
        logger.info(f"Payment status: {payment.id}, status: {payment.status}")
        
        return PaymentStatusResponse(
            provider_payment_id=payment.id,
            status=normalize_yookassa_status(payment.status, payment.paid),
            paid=payment.paid,
            amount=float(payment.amount.value) if payment.amount else 0.0,
            currency=payment.amount.currency if payment.amount else "RUB",
            created_at=payment.created_at,
            metadata=payment.metadata,
            confirmation_url=(
                payment.confirmation.confirmation_url
                if payment.confirmation
                else None
            ),
        )


    @retry_on_exception(attempts=3, base_delay=1.0, backoff_factor=2.0)
    @handle_yookassa_exceptions
    async def refund(
        self,
        payment_id: str,
        amount: Decimal | None = None,
        idempotency_key: str | None = None,
    ) -> RefundResponse:
        """Вернуть средства по платежу"""
        payment = await asyncio.to_thread(Payment.find_one, payment_id)
        
        refund_params = {
            "payment_id": payment_id,
            "amount": {
                "value": str(amount) if amount else payment.amount.value,
                "currency": payment.amount.currency
            }
        }
        
        refund = await asyncio.to_thread(
            Refund.create,
            params=refund_params,
            idempotency_key=idempotency_key or f"refund_{payment_id}",
        )
        
        logger.info(f"Refund created: {refund.id}, status: {refund.status}")
        
        return RefundResponse(
            refund_id=refund.id,
            status=refund.status,
            amount=float(refund.amount.value),
            currency=refund.amount.currency
        )


    async def create_subscription(
        self, customer_id: str, plan_id: str, idempotency_key: str
    ) -> CreateSubscriptionResponse:
        """Создать рекуррентную подписку (не реализовано в MVP)"""
        raise NotImplementedError("Recurring subscriptions not implemented in MVP")

    async def cancel_subscription(self, subscription_id: str) -> None:
        """Отменить рекуррентную подписку (не реализовано в MVP)"""
        raise NotImplementedError("Recurring subscriptions not implemented in MVP")
