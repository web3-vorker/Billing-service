from decimal import Decimal
from typing import Protocol

from app.schemas.payment import (
    ChargeResponse,
    PaymentStatusResponse,
    RefundResponse,
    CancelResponse,
    CreateSubscriptionResponse
)


class PaymentClient(Protocol):
    provider_name: str

    async def charge(
        self,
        amount: Decimal,
        currency: str,
        idempotency_key: str,
        return_url: str,
        **kwargs,
    ) -> ChargeResponse:
        """Списание средств"""
        ...

    async def get_payment_status(
        self,
        payment_id: str | None = None,
        idempotency_key: str | None = None
    ) -> PaymentStatusResponse:
        """Узнать текущий статус платежа"""
        ...

    async def refund(
        self,
        payment_id: str,
        amount: Decimal | None = None,
        idempotency_key: str | None = None,
    ) -> RefundResponse:
        """Вернуть деньги (полностью или частично)"""
        ...

    async def cancel(
        self,
        payment_id: str,
        idempotency_key: str,
    ) -> CancelResponse:
        """Отменить платёж (если ещё не проведён)"""
        ...

    async def create_subscription(
        self,
        customer_id: str,
        plan_id: str,
        idempotency_key: str,
    ) -> CreateSubscriptionResponse:
        """Оформить рекуррентный платёж (подписка на автоплатежи)"""
        ...

    async def cancel_subscription(
        self,
        subscription_id: str,
    ) -> None:
        """Отменить подписку на автоплатежи"""
        ...