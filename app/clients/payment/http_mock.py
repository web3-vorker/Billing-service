"""HTTP client for the local, interactive mock payment provider."""

from decimal import Decimal

import httpx

from app.exceptions.payment_exceptions import YooKassaValidationError
from app.schemas.payment import (
    CancelResponse,
    ChargeResponse,
    CreateSubscriptionResponse,
    PaymentStatusResponse,
    RefundResponse,
)


class MockPaymentProviderClient:
    provider_name = "mock"

    def __init__(
        self,
        api_url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.transport = transport

    async def charge(
        self,
        amount: Decimal,
        currency: str,
        idempotency_key: str,
        return_url: str,
        **kwargs,
    ) -> ChargeResponse:
        result = await self._request(
            "POST",
            "/api/payments",
            json={
                "amount": str(amount),
                "currency": currency,
                "idempotency_key": idempotency_key,
                "return_url": return_url,
                "metadata": kwargs.get("metadata"),
            },
        )
        return ChargeResponse(
            provider_payment_id=result["id"],
            status=result["status"],
            confirmation_url=result["confirmation_url"],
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

        path = (
            f"/api/payments/{payment_id}"
            if payment_id is not None
            else f"/api/payments/by-idempotency-key/{idempotency_key}"
        )
        result = await self._request("GET", path)
        return PaymentStatusResponse(
            provider_payment_id=result["id"],
            status=result["status"],
            paid=result["status"] == "paid",
            amount=float(result["amount"]),
            currency=result["currency"],
            created_at=result["created_at"],
            metadata=result.get("metadata"),
            confirmation_url=result.get("confirmation_url"),
        )

    async def cancel(
        self,
        payment_id: str,
        idempotency_key: str,
    ) -> CancelResponse:
        result = await self._request(
            "POST", f"/api/payments/{payment_id}/cancel"
        )
        return CancelResponse(
            provider_payment_id=result["id"],
            status=result["status"],
            cancelled=result["status"] == "canceled",
        )

    async def refund(
        self,
        payment_id: str,
        amount: Decimal | None = None,
        idempotency_key: str | None = None,
    ) -> RefundResponse:
        raise NotImplementedError("Refunds are not supported by the mock provider")

    async def create_subscription(
        self,
        customer_id: str,
        plan_id: str,
        idempotency_key: str,
    ) -> CreateSubscriptionResponse:
        raise NotImplementedError(
            "Subscriptions are not supported by the mock provider"
        )

    async def cancel_subscription(self, subscription_id: str) -> None:
        raise NotImplementedError(
            "Subscriptions are not supported by the mock provider"
        )

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        async with httpx.AsyncClient(
            transport=self.transport,
            timeout=10,
        ) as client:
            response = await client.request(
                method,
                f"{self.api_url}{path}",
                **kwargs,
            )
        response.raise_for_status()
        return response.json()
