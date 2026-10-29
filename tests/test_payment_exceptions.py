import json
from uuid import uuid4

import pytest
from fastapi import Request

from app.exceptions.custom_exceptions import (
    OnboardingAPIError,
    PaymentFailedError,
    PaymentProcessingError,
)
from app.routers.main import handle_onboarding_error


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/internal/onboarding/payment",
            "headers": [],
            "query_string": b"",
            "server": ("test", 80),
            "client": ("test", 1),
            "scheme": "http",
            "http_version": "1.1",
        }
    )


@pytest.mark.parametrize(
    ("error", "status_code", "error_code"),
    [
        (PaymentFailedError("Card declined"), 402, "payment_failed"),
        (
            PaymentProcessingError("Payment is still pending"),
            503,
            "payment_processing_error",
        ),
    ],
)
@pytest.mark.asyncio
async def test_payment_errors_use_onboarding_http_handler(
    error: OnboardingAPIError,
    status_code: int,
    error_code: str,
) -> None:
    response = await handle_onboarding_error(_request(), error)

    assert response.status_code == status_code
    assert json.loads(response.body) == {
        "error": error_code,
        "message": str(error),
    }
