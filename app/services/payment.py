import logging
from decimal import Decimal, InvalidOperation
from uuid import UUID

import httpx

from app.clients.payment.payment_client import PaymentClient
from app.exceptions.custom_exceptions import PaymentCreationError, PaymentFailedError
from app.models.payments import Payment
from app.repositories.payment import PaymentRepository
from app.schemas.payment import (
    PaymentCreate,
    PaymentHistoryItem,
    PaymentResponse,
    YooKassaPaymentObject,
)


logger = logging.getLogger(__name__)


class PaymentService:
    """Coordinate local payment attempts with the configured provider."""

    def __init__(
        self,
        payment_repo: PaymentRepository,
        payment_client: PaymentClient,
    ) -> None:
        self.payment_repo = payment_repo
        self.payment_client = payment_client

    async def pay_subscription(
        self,
        onboarding_id: UUID | str | None,
        amount: Decimal,
        return_url: str,
        currency: str = "RUB",
        provider: str | None = None,
        payment_type: str = "initial",
        user_id: UUID | None = None,
        business_account_id: UUID | None = None,
        subscription_id: UUID | None = None,
        idempotency_key: str | None = None,
    ) -> PaymentResponse:
        payment = await self.payment_repo.reserve_attempt(
            PaymentCreate(
                onboarding_id=onboarding_id,
                user_id=user_id,
                business_account_id=business_account_id,
                subscription_id=subscription_id,
                amount=amount,
                provider=provider or getattr(
                    self.payment_client, "provider_name", "yookassa"
                ),
                currency=currency,
                payment_type=payment_type,
                idempotency_key=idempotency_key,
                status="processing",
            )
        )
        await self.payment_repo.session.commit()

        if payment.status == "paid":
            return self._response(payment)

        if payment.provider_payment_id:
            status = await self.payment_client.get_payment_status(
                payment_id=payment.provider_payment_id
            )
            status_to_persist = status.status
            if (
                payment.payment_type == "renewal"
                and status.status == "paid"
                and payment.status != "paid"
            ):
                status_to_persist = "processing"
            await self.payment_repo.update_provider_payment(
                payment_id=payment.id,
                provider_payment_id=status.provider_payment_id,
                confirmation_url=status.confirmation_url,
                status=status_to_persist,
            )
            if status.status == "paid" and payment.payment_type != "renewal":
                await self.payment_repo.mark_paid(status.provider_payment_id)
            await self.payment_repo.session.commit()
            payment.provider_payment_id = status.provider_payment_id
            payment.confirmation_url = status.confirmation_url
            if status.status == "pending" and not status.confirmation_url:
                raise PaymentCreationError(
                    "YooKassa payment has no confirmation URL"
                )
            response = self._response(payment)
            response.status = status.status
            return response

        # The local attempt UUID is stable across retries after a timeout.
        metadata = {"payment_attempt_id": str(payment.id)}
        if onboarding_id is not None:
            metadata["onboarding_id"] = str(onboarding_id)
        if business_account_id is not None:
            metadata["business_account_id"] = str(business_account_id)
        if subscription_id is not None:
            metadata["subscription_id"] = str(subscription_id)

        result = await self.payment_client.charge(
            amount=Decimal(str(payment.amount)),
            currency=payment.currency,
            idempotency_key=str(payment.id),
            return_url=return_url,
            metadata=metadata,
        )

        status_to_persist = result.status
        if payment.payment_type == "renewal" and result.status == "paid":
            status_to_persist = "processing"
        await self.payment_repo.update_provider_payment(
            payment_id=payment.id,
            provider_payment_id=result.provider_payment_id,
            confirmation_url=result.confirmation_url,
            status=status_to_persist,
        )
        if result.status == "paid" and payment.payment_type != "renewal":
            await self.payment_repo.mark_paid(result.provider_payment_id)
        await self.payment_repo.session.commit()

        payment.provider_payment_id = result.provider_payment_id
        payment.confirmation_url = result.confirmation_url
        if result.status == "pending" and not result.confirmation_url:
            raise PaymentCreationError(
                "YooKassa created a payment without a confirmation URL"
            )
        response = self._response(payment)
        response.status = result.status
        return response


    @staticmethod
    def _response(payment: Payment) -> PaymentResponse:
        return PaymentResponse.model_validate(payment)

    async def payment_success(self, provider_payment_id: str) -> Payment | None:
        await self.payment_repo.mark_paid(provider_payment_id)
        await self.payment_repo.session.commit()

        payment = await self.payment_repo.get_by_provider_payment_id(provider_payment_id)
        if payment is None:
            logger.error("Paid provider payment %s was not found locally", provider_payment_id)
        
        return payment

    async def payment_canceled(
        self,
        provider_payment_id: str,
        onboarding_id: UUID,
    ) -> Payment | None:
        payment = await self.payment_repo.get_by_provider_payment_id(provider_payment_id)
        if payment is None:
            logger.error("Canceled provider payment %s was not found locally", provider_payment_id)
            return None

        if payment.onboarding_id != onboarding_id:
            logger.error(
                "Payment %s does not belong to onboarding session %s",
                provider_payment_id,
                onboarding_id,
            )
            raise PaymentFailedError(
                f"Payment {provider_payment_id} does not belong to "
                f"onboarding session {onboarding_id}"
            )

        if payment.status in {"canceled", "paid"}:
            return payment

        if payment.provider_payment_id is None:
            raise PaymentFailedError(
                "Payment has not been created by the provider and cannot be cancelled"
            )

        cancellation = await self.payment_client.cancel(
            provider_payment_id,
            idempotency_key=f"cancel-{payment.id}",
        )
        if cancellation.provider_payment_id != provider_payment_id:
            raise PaymentFailedError(
                f"Payment provider returned a different ID while cancelling "
                f"{provider_payment_id}"
            )
        if cancellation.status == "paid":
            await self.payment_repo.mark_paid(provider_payment_id)
            await self.payment_repo.session.commit()
            return await self.payment_repo.get_by_provider_payment_id(
                provider_payment_id
            )
        if cancellation.status == "pending":
            payment.status = "pending"
            await self.payment_repo.session.commit()
            return payment
        if cancellation.status != "canceled":
            logger.error(
                "Failed to cancel provider payment %s, status: %s",
                provider_payment_id,
                cancellation.status,
            )
            raise PaymentFailedError(
                f"Failed to cancel payment with id {provider_payment_id}"
            )

        await self.payment_repo.mark_canceled(provider_payment_id)
        await self.payment_repo.session.commit()
        return await self.payment_repo.get_by_provider_payment_id(provider_payment_id)

    async def get_payments_history(
        self,
        user_id: UUID,
        offset: int,
        limit: int,
    ) -> list[PaymentHistoryItem]:
        payments = await self.payment_repo.list_payments(
            user_id=user_id,
            offset=offset,
            limit=limit,
        )
        return [self._history_item(payment) for payment in payments]

    async def get_business_account_payments(
        self,
        user_id: UUID,
        business_account_id: UUID,
        offset: int,
        limit: int,
    ) -> list[PaymentHistoryItem]:
        payments = await self.payment_repo.list_payments(
            user_id=user_id,
            business_account_id=business_account_id,
            offset=offset,
            limit=limit,
        )
        return [self._history_item(payment) for payment in payments]

    @staticmethod
    def _history_item(payment: Payment) -> PaymentHistoryItem:
        return PaymentHistoryItem(
            created_at=payment.created_at,
            amount=payment.amount,
            currency=payment.currency,
            payment_type=payment.payment_type,
            status=payment.status,
        )

    async def record_payment_canceled(
        self,
        provider_payment_id: str,
    ) -> tuple[Payment | None, bool]:
        payment = await self.payment_repo.get_by_provider_payment_id(provider_payment_id)
        if payment is None or payment.status in {"canceled", "paid"}:
            return payment, False

        changed = await self.payment_repo.mark_canceled(provider_payment_id)
        await self.payment_repo.session.commit()
        payment = await self.payment_repo.get_by_provider_payment_id(provider_payment_id)
        return payment, changed

    async def verify_payment_data(
        self,
        payment_object: YooKassaPaymentObject,
    ) -> bool:
        payment = await self.payment_repo.get_by_provider_payment_id(payment_object.id)
        if payment is None:
            logger.warning("Payment %s not found for verification", payment_object.id)
            return False

        provider_payment = await self.payment_client.get_payment_status(
            payment_id=payment_object.id
        )
        webhook_status = (
            "paid"
            if payment_object.status == "succeeded" and payment_object.paid
            else "canceled"
            if payment_object.status == "canceled"
            else "pending"
        )
        try:
            amounts_match = (
                Decimal(str(provider_payment.amount)) == Decimal(str(payment.amount))
                and provider_payment.currency == payment.currency
                and Decimal(payment_object.amount.value) == Decimal(str(payment.amount))
                and payment_object.amount.currency == payment.currency
            )
        except InvalidOperation:
            amounts_match = False

        if (
            provider_payment.provider_payment_id != payment_object.id
            or provider_payment.status != webhook_status
            or payment.status not in {"processing", "pending", webhook_status}
            or not amounts_match
        ):
            logger.warning(
                "Payment data mismatch for %s: local=%s %s %s, provider=%s %s %s, "
                "webhook=%s %s %s",
                payment_object.id,
                payment.status,
                payment.amount,
                payment.currency,
                provider_payment.status,
                provider_payment.amount,
                provider_payment.currency,
                webhook_status,
                payment_object.amount.value,
                payment_object.amount.currency,
            )
            return False

        return True
