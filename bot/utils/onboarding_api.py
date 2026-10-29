"""HTTP-клиент внутреннего API onboarding-сервиса."""

import asyncio
from typing import Any
from uuid import UUID

import aiohttp

from bot.config.config import bot_config


class OnboardingAPIError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.error_code = error_code


class OnboardingAPI:
    def __init__(self, base_url: str | None = None, api_key: str | None = None) -> None:
        self.base_url = (base_url or bot_config.onboarding_api_url).rstrip("/")
        self.api_key = api_key or bot_config.billing_service_key
        self.timeout = aiohttp.ClientTimeout(total=30)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        tg_id: int | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        headers = {"X-Billing-Service-Key": self.api_key}
        if tg_id is not None:
            headers["X-TG-ID"] = str(tg_id)
        if extra_headers:
            headers.update(extra_headers)
        try:
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                async with session.request(
                    method,
                    f"{self.base_url}{path}",
                    headers=headers,
                    json=json,
                    params=params,
                ) as response:
                    if response.status < 200 or response.status >= 300:
                        try:
                            error_payload = await response.json()
                        except (aiohttp.ContentTypeError, ValueError):
                            error_payload = {}
                        error_code = (
                            error_payload.get("error")
                            if isinstance(error_payload, dict)
                            else None
                        )
                        error_message = (
                            error_payload.get("message")
                            if isinstance(error_payload, dict)
                            else None
                        )
                        raise OnboardingAPIError(
                            error_message
                            if isinstance(error_message, str)
                            else f"Onboarding API returned HTTP {response.status}",
                            status=response.status,
                            error_code=(
                                error_code if isinstance(error_code, str) else None
                            ),
                        )
                    try:
                        data = await response.json()
                    except (aiohttp.ContentTypeError, ValueError) as exc:
                        raise OnboardingAPIError(
                            "Onboarding API returned an invalid JSON response"
                        ) from exc
                    if not isinstance(data, dict):
                        raise OnboardingAPIError(
                            "Onboarding API returned an unexpected response"
                        )
                    return data
        except OnboardingAPIError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise OnboardingAPIError("Unable to reach the onboarding API") from exc

    async def create_session(
        self,
        *,
        owner_tg_id: int,
        business_name: str,
        working_hours_start: str,
        working_hours_end: str,
        weekend_days: list[int],
        plan: str,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "owner_tg_id": owner_tg_id,
            "business_name": business_name,
            "working_hours_start": working_hours_start,
            "working_hours_end": working_hours_end,
            "weekend_days": weekend_days,
            "plan": plan,
        }
        if username is not None:
            payload["username"] = username
        if first_name is not None:
            payload["first_name"] = first_name
        if last_name is not None:
            payload["last_name"] = last_name

        return await self._request(
            "POST",
            "/internal/onboarding/sessions",
            json=payload,
            tg_id=owner_tg_id,
        )

    async def get_or_create_user(
        self,
        *,
        owner_tg_id: int,
        username: str | None = None,
        first_name: str | None = None,
        last_name: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            key: value
            for key, value in {
                "username": username,
                "first_name": first_name,
                "last_name": last_name,
            }.items()
            if value is not None
        }
        return await self._request(
            "POST",
            "/internal/onboarding/users",
            json=payload,
            tg_id=owner_tg_id,
        )

    async def get_plans(self) -> dict[str, Any]:
        return await self._request("GET", "/internal/onboarding/plans")

    async def get_session(
        self, onboarding_id: UUID, *, owner_tg_id: int
    ) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/internal/onboarding/sessions/{onboarding_id}",
            tg_id=owner_tg_id,
        )

    async def list_business_accounts(
        self,
        *,
        owner_tg_id: int,
    ) -> dict[str, Any]:
        return await self._request(
            "GET",
            "/internal/onboarding/business-accounts",
            tg_id=owner_tg_id,
        )

    async def get_business_account_dashboard(
        self,
        *,
        owner_tg_id: int,
    ) -> dict[str, Any]:
        return await self._request(
            "GET",
            "/internal/onboarding/business-accounts/dashboard",
            tg_id=owner_tg_id,
        )

    async def get_business_account(
        self,
        account_id: UUID,
        *,
        owner_tg_id: int,
    ) -> dict[str, Any]:
        return await self._request(
            "GET",
            f"/internal/onboarding/business-accounts/{account_id}",
            tg_id=owner_tg_id,
        )

    async def get_business_account_payments(
        self,
        account_id: UUID,
        *,
        owner_tg_id: int,
        offset: int = 0,
        limit: int = 5,
    ) -> dict[str, Any]:
        return await self._request(
            "GET",
            "/internal/onboarding/business-accounts/payments",
            params={
                "business_account_id": str(account_id),
                "offset": str(offset),
                "limit": str(limit),
            },
            tg_id=owner_tg_id,
        )

    async def renew_subscription(
        self,
        account_id: UUID,
        return_url: str,
        *,
        owner_tg_id: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/internal/onboarding/renew-subscription",
            params={
                "business_account_id": str(account_id),
                "return_url": return_url,
            },
            tg_id=owner_tg_id,
            extra_headers={"Idempotency-Key": idempotency_key},
        )

    async def provision_business(
        self,
        onboarding_id: UUID,
        bot_token: str,
        *,
        owner_tg_id: int,
        bot_tg_id: int,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/internal/onboarding/sessions/{onboarding_id}/provision",
            json={"bot_token": bot_token, "bot_tg_id": bot_tg_id},
            tg_id=owner_tg_id,
        )

    async def create_payment(
        self,
        onboarding_id: UUID,
        return_url: str,
        *,
        owner_tg_id: int,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/internal/onboarding/sessions/{onboarding_id}/payment",
            json={"return_url": return_url},
            tg_id=owner_tg_id,
        )

    async def cancel_payment(
        self,
        onboarding_id: UUID,
        *,
        owner_tg_id: int,
        provider_payment_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/internal/onboarding/sessions/{onboarding_id}/payment/cancel",
            json={"provider_payment_id": provider_payment_id},
            tg_id=owner_tg_id,
        )

    async def cancel_session(
        self,
        onboarding_id: UUID,
        *,
        owner_tg_id: int,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/internal/onboarding/sessions/{onboarding_id}/cancel",
            tg_id=owner_tg_id,
        )

    async def retry(
        self,
        onboarding_id: UUID,
        return_url: str,
        *,
        owner_tg_id: int,
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            f"/internal/onboarding/sessions/{onboarding_id}/retry",
            params={"return_url": return_url},
            tg_id=owner_tg_id,
        )


onboarding_api = OnboardingAPI()
