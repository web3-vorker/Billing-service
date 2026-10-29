import json

import httpx
import pytest

from app.clients.gateway import GatewayClient
from app.config.onboarding_config import config
from app.schemas.gateway import (
    ActivateBotRequest,
    DeactivateBotRequest,
    RegisterBotRequest,
)


@pytest.mark.asyncio
async def test_gateway_client_uses_onboarding_service_key_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "onboarding_service_key", "shared-test-key")
    captured_headers: httpx.Headers | None = None

    async def handle_request(request: httpx.Request) -> httpx.Response:
        nonlocal captured_headers
        captured_headers = request.headers
        json.loads(await request.aread())
        return httpx.Response(
            200,
            json={
                "bot_tg_id": 456,
                "bot_username": "appointme_connect_bot",
                "runtime_started": True,
            },
        )

    client = GatewayClient()
    client._client = httpx.AsyncClient(
        base_url="http://gateway.test",
        transport=httpx.MockTransport(handle_request),
        headers=client._headers,
    )
    try:
        response = await client.register_bot(
            RegisterBotRequest(
                bot_token="telegram-test-token",
                api_key="business-api-key",
                owner_tg_id=123,
            )
        )
    finally:
        await client._client.aclose()

    assert response.bot_tg_id == 456
    assert response.bot_username == "appointme_connect_bot"
    assert captured_headers is not None
    assert captured_headers["X-API-Key"] == "shared-test-key"


@pytest.mark.asyncio
async def test_gateway_client_sends_numeric_bot_id_for_activation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "onboarding_service_key", "shared-test-key")
    captured_payload: dict | None = None

    async def handle_request(request: httpx.Request) -> httpx.Response:
        nonlocal captured_payload
        captured_payload = json.loads(await request.aread())
        return httpx.Response(
            200,
            json={"success": True, "message": "activated"},
        )

    client = GatewayClient()
    client._client = httpx.AsyncClient(
        base_url="http://gateway.test",
        transport=httpx.MockTransport(handle_request),
        headers=client._headers,
    )
    try:
        response = await client.activate_bot(
            ActivateBotRequest(bot_tg_id=8250868508)
        )
    finally:
        await client._client.aclose()

    assert response.success is True
    assert captured_payload == {
        "bot_token": None,
        "bot_tg_id": 8250868508,
    }


@pytest.mark.asyncio
async def test_gateway_client_sends_numeric_bot_id_for_deactivation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "onboarding_service_key", "shared-test-key")
    captured_payload: dict | None = None

    async def handle_request(request: httpx.Request) -> httpx.Response:
        nonlocal captured_payload
        captured_payload = json.loads(await request.aread())
        return httpx.Response(
            200,
            json={"success": True, "message": "deactivated"},
        )

    client = GatewayClient()
    client._client = httpx.AsyncClient(
        base_url="http://gateway.test",
        transport=httpx.MockTransport(handle_request),
        headers=client._headers,
    )
    try:
        response = await client.deactivate_bot(
            DeactivateBotRequest(bot_tg_id=8250868508)
        )
    finally:
        await client._client.aclose()

    assert response.success is True
    assert captured_payload == {"bot_tg_id": 8250868508}


def test_gateway_client_fails_when_shared_service_key_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "onboarding_service_key", "")

    with pytest.raises(RuntimeError, match="ONBOARDING_SERVICE_KEY"):
        GatewayClient()
