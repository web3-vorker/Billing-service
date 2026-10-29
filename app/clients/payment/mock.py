"""In-memory payment client for local and automated integration tests."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from app.exceptions.payment_exceptions import YooKassaValidationError
from app.schemas.payment import (
    CancelResponse,
    ChargeResponse,
    CreateSubscriptionResponse,
    PaymentStatusResponse,
    RefundResponse,
)


@dataclass
class _MockPayment:
    id: str
    idempotency_key: str
    amount: Decimal
    currency: str
    return_url: str
    metadata: dict | None
    status: str = "pending"
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    @property
    def confirmation_url(self) -> str | None:
        if self.status != "pending":
            return None
        return f"http://mock-payment.local/pay/{self.id}"


class MockPaymentClient:
    """Simulate provider payments without making external network calls."""

    provider_name = "mock"
    _allowed_statuses = {"pending", "paid", "canceled"}

    def __init__(self, initial_status: str = "pending") -> None:
        self._validate_status(initial_status)
        self.initial_status = initial_status
        self._payments: dict[str, _MockPayment] = {}
        self._payments_by_idempotency_key: dict[str, str] = {}

    async def charge(
        self,
        amount: Decimal,
        currency: str,
        idempotency_key: str,
        return_url: str,
        **kwargs,
    ) -> ChargeResponse:
        existing_id = self._payments_by_idempotency_key.get(idempotency_key)
        if existing_id is not None:
            payment = self._payments[existing_id]
            return ChargeResponse(
                provider_payment_id=payment.id,
                status=payment.status,
                confirmation_url=payment.confirmation_url,
            )

        payment_id = f"mock_{uuid4().hex}"
        payment = _MockPayment(
            id=payment_id,
            idempotency_key=idempotency_key,
            amount=Decimal(str(amount)),
            currency=currency,
            return_url=return_url,
            metadata=kwargs.get("metadata"),
            status=self.initial_status,
        )
        self._payments[payment_id] = payment
        self._payments_by_idempotency_key[idempotency_key] = payment_id
        return ChargeResponse(
            provider_payment_id=payment.id,
            status=payment.status,
            confirmation_url=payment.confirmation_url,
        )

    async def get_payment_status(
        self,
        payment_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> PaymentStatusResponse:
        if payment_id is None and idempotency_key is None:
            raise YooKassaValidationError(
                "Either payment_id or idempotency_key must be provided"
            )

        if payment_id is None and idempotency_key is not None:
            payment_id = self._payments_by_idempotency_key.get(idempotency_key)
        payment = self._payments.get(payment_id or "")
        if payment is None:
            raise YooKassaValidationError("Mock payment was not found")

        return PaymentStatusResponse(
            provider_payment_id=payment.id,
            status=payment.status,
            paid=payment.status == "paid",
            amount=float(payment.amount),
            currency=payment.currency,
            created_at=payment.created_at,
            metadata=payment.metadata,
            confirmation_url=payment.confirmation_url,
        )

    def set_payment_status(self, payment_id: str, status: str) -> None:
        self._validate_status(status)
        payment = self._payments.get(payment_id)
        if payment is None:
            raise YooKassaValidationError("Mock payment was not found")
        payment.status = status

    def get_return_url(self, payment_id: str) -> str:
        return self._get_payment(payment_id).return_url

    async def cancel(
        self,
        payment_id: str,
        idempotency_key: str,
    ) -> CancelResponse:
        payment = self._get_payment(payment_id)
        cancelled = payment.status == "pending"
        if cancelled:
            payment.status = "canceled"
        return CancelResponse(
            provider_payment_id=payment.id,
            status=payment.status,
            cancelled=cancelled,
        )

    async def refund(
        self,
        payment_id: str,
        amount: Decimal | None = None,
        idempotency_key: str | None = None,
    ) -> RefundResponse:
        payment = self._get_payment(payment_id)
        refund_amount = Decimal(str(amount)) if amount is not None else payment.amount
        if refund_amount <= 0 or refund_amount > payment.amount:
            raise YooKassaValidationError("Invalid mock refund amount")
        return RefundResponse(
            refund_id=f"mock_refund_{uuid4().hex}",
            status="succeeded",
            amount=float(refund_amount),
            currency=payment.currency,
        )

    async def create_subscription(
        self,
        customer_id: str,
        plan_id: str,
        idempotency_key: str,
    ) -> CreateSubscriptionResponse:
        raise NotImplementedError("Recurring subscriptions are not implemented")

    async def cancel_subscription(self, subscription_id: str) -> None:
        raise NotImplementedError("Recurring subscriptions are not implemented")

    def _get_payment(self, payment_id: str) -> _MockPayment:
        payment = self._payments.get(payment_id)
        if payment is None:
            raise YooKassaValidationError("Mock payment was not found")
        return payment

    @classmethod
    def _validate_status(cls, status: str) -> None:
        if status not in cls._allowed_statuses:
            raise ValueError(
                f"Unsupported mock payment status {status!r}; "
                f"expected one of {sorted(cls._allowed_statuses)}"
            )
