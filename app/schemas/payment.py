"""Схемы для работы с платежами и YooKassa"""
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field
from uuid import UUID
from typing import Optional
from datetime import datetime
from pydantic import HttpUrl


# Request для создания платежа
class CreatePaymentRequest(BaseModel):
    onboarding_id: UUID = Field(..., description="ID онбординг сессии")
    amount: float = Field(..., description="Сумма платежа")
    currency: str = Field(default="RUB", description="Валюта платежа")
    description: str = Field(..., description="Описание платежа")
    return_url: Optional[str] = Field(None, description="URL для возврата после оплаты")


# Response создания платежа
class CreatePaymentResponse(BaseModel):
    payment_id: UUID = Field(..., description="Internal payment ID")
    provider_payment_id: str = Field(..., description="ID платежа от провайдера")
    confirmation_url: str = Field(..., description="URL для оплаты")
    status: str = Field(..., description="Статус платежа")


# Request для получения статуса платежа
class PaymentStatusRequest(BaseModel):
    onboarding_id: UUID = Field(..., description="ID онбординг сессии")
    provider_payment_id: str = Field(..., description="ID платежа от провайдера")


# Webhook от YooKassa
class YooKassaAmount(BaseModel):
    """Сумма и валюта платежа"""
    value: str = Field(..., description="Сумма платежа")
    currency: str = Field(..., description="Валюта (RUB)")


class YooKassaPaymentObject(BaseModel):
    """Объект платежа от YooKassa в webhook"""
    id: str = Field(..., description="ID платежа в YooKassa")
    status: str = Field(..., description="Статус платежа (succeeded, canceled, waiting_for_capture)")
    amount: YooKassaAmount = Field(..., description="Сумма и валюта")
    income_amount: Optional[YooKassaAmount] = Field(None, description="Сумма, которая будет зачислена")
    description: Optional[str] = Field(None, description="Описание платежа")
    recipient: Optional[dict] = Field(None, description="Получатель платежа")
    payment_method: Optional[dict] = Field(None, description="Способ оплаты")
    captured_at: Optional[str] = Field(None, description="Время списания средств")
    created_at: str = Field(..., description="Время создания платежа")
    expires_at: Optional[str] = Field(None, description="Время до которого можно подтвердить или отменить платеж")
    confirmation: Optional[dict] = Field(None, description="Способ подтверждения платежа")
    test: bool = Field(..., description="Признак тестового платежа")
    refunded_amount: Optional[YooKassaAmount] = Field(None, description="Сумма возврата")
    paid: bool = Field(..., description="Признак оплаты заказа")
    refundable: bool = Field(..., description="Возможность провести возврат")
    metadata: Optional[dict] = Field(None, description="Метаданные платежа")
    cancellation_details: Optional[dict] = Field(None, description="Детали отмены платежа")
    authorization_details: Optional[dict] = Field(None, description="Детали авторизации платежа")


class YooKassaRefundObject(BaseModel):
    """Объект возврата от YooKassa в webhook"""
    id: str = Field(..., description="ID возврата в YooKassa")
    payment_id: str = Field(..., description="ID платежа для которого делается возврат")
    status: str = Field(..., description="Статус возврата (succeeded, canceled)")
    amount: YooKassaAmount = Field(..., description="Сумма возврата")
    created_at: str = Field(..., description="Время создания возврата")
    description: Optional[str] = Field(None, description="Описание возврата")
    receipt_registration: Optional[str] = Field(None, description="Статус регистрации чека")


class YooKassaWebhook(BaseModel):
    """
    Webhook уведомление от YooKassa
    
    Отправляется при изменении статуса платежа или возврата.
    """
    type: str = Field(..., description="Тип уведомления (всегда 'notification')")
    event: str = Field(
        ..., 
        description="Событие (payment.succeeded, payment.canceled, refund.succeeded, payment.waiting_for_capture)"
    )
    object: dict = Field(..., description="Объект платежа или возврата")
    
    def get_payment_object(self) -> Optional[YooKassaPaymentObject]:
        """Получить типизированный объект платежа"""
        if self.event.startswith("payment."):
            return YooKassaPaymentObject(**self.object)
        return None
    
    def get_refund_object(self) -> Optional[YooKassaRefundObject]:
        """Получить типизированный объект возврата"""
        if self.event.startswith("refund."):
            return YooKassaRefundObject(**self.object)
        return None


# YooKassa API Request для создания платежа
class YooKassaCreatePaymentRequest(BaseModel):
    amount: dict = Field(..., description="Сумма и валюта {'value': '999.00', 'currency': 'RUB'}")
    confirmation: dict = Field(..., description="Способ подтверждения {'type': 'redirect', 'return_url': '...'}")
    capture: bool = Field(default=True, description="Автоматическое списание")
    description: str = Field(..., description="Описание платежа")
    metadata: Optional[dict] = Field(None, description="Метаданные")


# YooKassa API Response
class YooKassaCreatePaymentResponse(BaseModel):
    id: str = Field(..., description="ID платежа в YooKassa")
    status: str = Field(..., description="Статус платежа")
    amount: dict = Field(..., description="Сумма и валюта")
    confirmation: dict = Field(..., description="URL для оплаты")
    created_at: str = Field(..., description="Время создания")
    metadata: Optional[dict] = Field(None, description="Метаданные")


# YooKassa API Request для возврата
class YooKassaCreateRefundRequest(BaseModel):
    amount: dict = Field(..., description="Сумма и валюта {'value': '999.00', 'currency': 'RUB'}")
    payment_id: str = Field(..., description="ID платежа")
    onboarding_id: UUID = Field(..., description="ID онбординг сессии")


# Объект возрата средств
class YooKassaRefundObject(BaseModel):
    id: str = Field(..., description="ID платежа в YooKassa")
    status: str = Field(..., description="Статус платежа")
    amount: dict = Field(..., description="Сумма и валюта")
    metadata: Optional[dict] = Field(None, description="Метаданные")
    payment_id: str = Field(..., description="ID платежа")
    refund_authorization_details: dict = Field(..., description="Детали возврата")
    created_at: str = Field(..., description="Время создания")


# Internal Payment Schema
class PaymentCreate(BaseModel):
    user_id: UUID | None = None
    business_account_id: UUID | None = None
    subscription_id: UUID | None = None
    onboarding_id: UUID | None = None
    provider: str = "yookassa"
    provider_payment_id: str | None = None
    idempotency_key: str | None = None
    payment_type: str = "initial"
    confirmation_url: str | None = None
    amount: Decimal
    currency: str = "RUB"
    status: str = "pending"
    paid_at: datetime | None = None
    attempts: int = 0
    error_message: str | None = None


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID | None = None
    user_id: UUID | None = None
    business_account_id: UUID | None = None
    subscription_id: UUID | None = None
    onboarding_id: UUID | None = None
    provider: str
    provider_payment_id: str | None = None
    idempotency_key: str | None = None
    payment_type: str = "initial"
    confirmation_url: str | None = None
    amount: Decimal
    currency: str
    status: str
    created_at: datetime | None = None
    updated_at: datetime | None = None
    paid_at: datetime | None = None
    attempts: int = 0
    error_message: str | None = None


class PaymentHistoryItem(BaseModel):
    created_at: datetime
    amount: Decimal
    currency: str
    payment_type: str
    status: str


class PaymentUpdate(BaseModel):
    user_id: UUID | None = None
    business_account_id: UUID | None = None
    subscription_id: UUID | None = None
    onboarding_id: UUID | None = None
    provider: str | None = None
    provider_payment_id: str | None = None
    idempotency_key: str | None = None
    payment_type: str | None = None
    confirmation_url: str | None = None
    amount: Decimal | None = None
    currency: str | None = None
    status: str | None = None
    paid_at: datetime | None = None
    attempts: int | None = None
    error_message: str | None = None


class PaymentRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID | None = None
    business_account_id: UUID | None = None
    subscription_id: UUID | None = None
    onboarding_id: UUID | None = None
    provider: str
    provider_payment_id: str | None = None
    idempotency_key: str | None = None
    payment_type: str
    confirmation_url: str | None = None
    amount: Decimal
    currency: str
    status: str
    created_at: datetime
    updated_at: datetime
    paid_at: datetime | None = None
    attempts: int
    error_message: str | None = None


# Response списания средств
class ChargeResponse(BaseModel):
    provider_payment_id: str
    status: str
    confirmation_url: str | None = None


# Response получения статуса платежа
class PaymentStatusResponse(BaseModel):
    provider_payment_id: str
    status: str
    paid: bool
    amount: float
    currency: str
    created_at: str
    metadata: Optional[dict] = None
    confirmation_url: str | None = None


class CancelOnboardingPaymentRequest(BaseModel):
    provider_payment_id: str | None = Field(
        None,
        description="ID платежа от провайдера; если не задан, выбирается активный платёж сессии",
    )
    

class CreateOnboardingPaymentRequest(BaseModel):
    return_url: HttpUrl


# Response возврата средств
class RefundResponse(BaseModel):
    refund_id: str
    status: str
    amount: float
    currency: str


# Response отмены платежа
class CancelResponse(BaseModel):
    provider_payment_id: str
    status: str
    cancelled: bool


# Response создания подписки
class CreateSubscriptionResponse(BaseModel):
    subscription_id: str
    status: str
    plan_id: str
    customer_id: str