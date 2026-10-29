import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.config.onboarding_config import config
from app.routers.webhook.yookassa import verify_yookassa_ip


def make_request(
    client_ip: str,
    headers: dict[str, str] | None = None,
) -> Request:
    encoded_headers = [
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in (headers or {}).items()
    ]
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/webhooks/yookassa",
            "raw_path": b"/webhooks/yookassa",
            "query_string": b"",
            "headers": encoded_headers,
            "client": (client_ip, 12345),
            "server": ("testserver", 443),
        }
    )


def test_yookassa_ip_accepts_cloudflare_client_ip_in_configured_cidr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "yookassa_webhook_ips", ["185.71.76.32/27"])
    request = make_request(
        "172.20.0.1",
        {"CF-Connecting-IP": "185.71.76.42"},
    )

    verify_yookassa_ip(request)


def test_yookassa_ip_accepts_direct_client_ip_in_configured_cidr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "yookassa_webhook_ips", ["2a02:5180::/32"])
    request = make_request("2a02:5180::1")

    verify_yookassa_ip(request)


def test_yookassa_ip_rejects_address_outside_configured_cidrs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "yookassa_webhook_ips", ["185.71.76.32/27"])
    request = make_request(
        "172.20.0.1",
        {"CF-Connecting-IP": "203.0.113.5"},
    )

    with pytest.raises(HTTPException) as exc_info:
        verify_yookassa_ip(request)

    assert exc_info.value.status_code == 403


def test_yookassa_ip_rejects_invalid_forwarded_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "yookassa_webhook_ips", ["185.71.76.32/27"])
    request = make_request(
        "172.20.0.1",
        {"CF-Connecting-IP": "not-an-ip"},
    )

    with pytest.raises(HTTPException) as exc_info:
        verify_yookassa_ip(request)

    assert exc_info.value.status_code == 403


def test_yookassa_ip_rejects_missing_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "yookassa_webhook_ips", [])
    request = make_request("185.71.76.42")

    with pytest.raises(HTTPException) as exc_info:
        verify_yookassa_ip(request)

    assert exc_info.value.status_code == 500
