import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest

from app.clients.backend import BackendClient
from app.schemas.backend import ActivateBusinessRequest, CreateBusinessRequest


@pytest.mark.asyncio
async def test_create_business_serializes_onboarding_uuid_as_json_string() -> None:
    onboarding_id = uuid4()
    captured_payload: dict | None = None
    captured_headers: httpx.Headers | None = None

    async def handle_request(request: httpx.Request) -> httpx.Response:
        nonlocal captured_payload, captured_headers
        captured_payload = json.loads(await request.aread())
        captured_headers = request.headers
        return httpx.Response(
            200,
            json={"business_id": 42, "api_key": "business-api-key"},
        )

    client = BackendClient()
    client._client = httpx.AsyncClient(
        base_url="http://backend.test",
        headers=client._headers,
        transport=httpx.MockTransport(handle_request),
    )
    request_data = CreateBusinessRequest(
        onboarding_id=onboarding_id,
        owner_tg_id=123,
        name="Test business",
        working_hours_start="09:00",
        working_hours_end="18:00",
        subscription_plan="Pro",
    )

    try:
        response = await client.create_business(request_data)
    finally:
        await client._client.aclose()

    assert response.business_id == 42
    assert captured_payload is not None
    assert captured_payload["onboarding_id"] == str(onboarding_id)
    assert captured_headers is not None
    assert "x-onboarding-service-key" in captured_headers
    assert "x-billing-service-key" not in captured_headers


@pytest.mark.asyncio
async def test_activate_business_serializes_expiration_as_utc_without_timezone() -> None:
    captured_payload: dict | None = None

    async def handle_request(request: httpx.Request) -> httpx.Response:
        nonlocal captured_payload
        captured_payload = json.loads(await request.aread())
        return httpx.Response(
            200,
            json={
                "business_id": 42,
                "is_active": True,
                "subscription_expires_at": "2026-11-01T00:00:00Z",
            },
        )

    client = BackendClient()
    client._client = httpx.AsyncClient(
        base_url="http://backend.test",
        transport=httpx.MockTransport(handle_request),
    )
    request_data = ActivateBusinessRequest(
        business_id=42,
        subscription_plan="Pro",
        subscription_expires_at=datetime(
            2026, 11, 1, 3, tzinfo=timezone(timedelta(hours=3))
        ),
    )

    try:
        response = await client.activate_business(request_data)
    finally:
        await client._client.aclose()

    assert response.business_id == 42
    assert captured_payload == {
        "subscription_plan": "Pro",
        "subscription_expires_at": "2026-11-01T00:00:00",
    }


@pytest.mark.asyncio
async def test_get_business_status_reads_current_activation_state() -> None:
    requested_path: str | None = None

    async def handle_request(request: httpx.Request) -> httpx.Response:
        nonlocal requested_path
        requested_path = request.url.path
        return httpx.Response(200, json={"status": "active"})

    client = BackendClient()
    client._client = httpx.AsyncClient(
        base_url="http://backend.test",
        transport=httpx.MockTransport(handle_request),
    )

    try:
        response = await client.get_business_status(42)
    finally:
        await client._client.aclose()

    assert requested_path == "/internal/onboarding/businesses/42"
    assert response.status == "active"


@pytest.mark.asyncio
async def test_get_business_status_raises_for_backend_errors() -> None:
    async def handle_request(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "unavailable"})

    client = BackendClient()
    client._client = httpx.AsyncClient(
        base_url="http://backend.test",
        transport=httpx.MockTransport(handle_request),
    )

    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.get_business_status(42)
    finally:
        await client._client.aclose()
