"""Development-only HTTP payment simulator with an interactive checkout page."""

import asyncio
import html
from contextlib import asynccontextmanager
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.clients.payment.mock import MockPaymentClient
from app.config.onboarding_config import config
from app.exceptions.payment_exceptions import YooKassaValidationError


store = MockPaymentClient()


class CreatePaymentPayload(BaseModel):
    amount: Decimal = Field(gt=0)
    currency: str = Field(min_length=3, max_length=3)
    idempotency_key: str = Field(min_length=1)
    return_url: str = Field(min_length=1)
    metadata: dict | None = None


def _require_mock_environment() -> None:
    if config.app_env not in {"development", "test"}:
        raise RuntimeError(
            "The mock payment provider is only available in development or test"
        )
    if config.payment_provider != "mock":
        raise RuntimeError("Set PAYMENT_PROVIDER=mock to enable the mock provider")
    if not config.mock_provider_webhook_secret:
        raise RuntimeError("MOCK_PROVIDER_WEBHOOK_SECRET must be configured")


@asynccontextmanager
async def lifespan(_: FastAPI):
    _require_mock_environment()
    app.state.webhook_sender = _send_webhook
    yield


app = FastAPI(
    title="Local Mock Payment Provider",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict[str, str]:
    _require_mock_environment()
    return {"status": "healthy", "provider": "mock"}


@app.post("/api/payments")
async def create_payment(data: CreatePaymentPayload) -> dict:
    _require_mock_environment()
    payment = await store.charge(
        amount=data.amount,
        currency=data.currency,
        idempotency_key=data.idempotency_key,
        return_url=data.return_url,
        metadata=data.metadata,
    )
    status = await store.get_payment_status(payment_id=payment.provider_payment_id)
    return {
        "id": payment.provider_payment_id,
        "status": payment.status,
        "amount": str(data.amount),
        "currency": data.currency,
        "created_at": status.created_at,
        "metadata": data.metadata,
        "confirmation_url": (
            f"{config.mock_payment_public_url}/pay/{payment.provider_payment_id}"
        ),
    }


@app.get("/api/payments/by-idempotency-key/{idempotency_key}")
async def get_payment_by_idempotency_key(idempotency_key: str) -> dict:
    _require_mock_environment()
    try:
        status = await store.get_payment_status(idempotency_key=idempotency_key)
    except YooKassaValidationError as exc:
        raise HTTPException(status_code=404, detail="Payment not found") from exc
    return _status_response(status)


@app.get("/api/payments/{payment_id}")
async def get_payment(payment_id: str) -> dict:
    _require_mock_environment()
    try:
        status = await store.get_payment_status(payment_id=payment_id)
    except YooKassaValidationError as exc:
        raise HTTPException(status_code=404, detail="Payment not found") from exc
    return _status_response(status)


@app.post("/api/payments/{payment_id}/cancel")
async def cancel_payment(payment_id: str, request: Request) -> dict:
    _require_mock_environment()
    status = await complete_payment(payment_id, "canceled")
    await request.app.state.webhook_sender(
        "payment.canceled",
        _webhook_payload(status, "payment.canceled"),
    )
    status = await store.get_payment_status(payment_id=payment_id)
    return _status_response(status)


@app.get("/pay/{payment_id}", response_class=HTMLResponse)
async def checkout_page(payment_id: str) -> HTMLResponse:
    _require_mock_environment()
    status = await _get_status_or_404(payment_id)
    if status.status != "pending":
        return HTMLResponse(_result_page(status.status, payment_id), status_code=200)

    amount = html.escape(f"{status.amount:.2f} {status.currency}")
    safe_id = html.escape(payment_id, quote=True)
    page = f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Тестовая оплата</title>
  <style>
    body {{ font: 16px system-ui, sans-serif; background: #f3f4f6; margin: 0; }}
    main {{ max-width: 440px; margin: 12vh auto; padding: 32px; background: white;
            border-radius: 16px; box-shadow: 0 12px 40px #0001; }}
    h1 {{ margin-top: 0; }} .amount {{ font-size: 28px; font-weight: 700; }}
    button {{ width: 100%; padding: 13px; margin-top: 12px; border: 0;
              border-radius: 8px; font-size: 16px; cursor: pointer; }}
    .pay {{ background: #2563eb; color: white; }} .cancel {{ background: #e5e7eb; }}
    small {{ color: #6b7280; }}
  </style>
</head>
<body><main>
  <h1>Тестовая оплата</h1>
  <p>Деньги не списываются.</p>
  <p class="amount">{amount}</p>
  <form method="post" action="/pay/{safe_id}/succeeded">
    <button class="pay" type="submit">Оплатить</button>
  </form>
  <form method="post" action="/pay/{safe_id}/canceled">
    <button class="cancel" type="submit">Отменить платёж</button>
  </form>
  <p><small>Mock Payment Provider</small></p>
</main></body></html>"""
    return HTMLResponse(page)


@app.post("/pay/{payment_id}/{outcome}", response_model=None)
async def submit_payment(
    payment_id: str,
    outcome: str,
    request: Request,
) -> RedirectResponse | HTMLResponse:
    _require_mock_environment()
    event = {
        "succeeded": "payment.succeeded",
        "canceled": "payment.canceled",
    }.get(outcome)
    if event is None:
        raise HTTPException(status_code=404, detail="Unsupported payment outcome")

    status = await complete_payment(payment_id, outcome)
    try:
        await request.app.state.webhook_sender(
            event,
            _webhook_payload(status, event),
        )
    except httpx.HTTPError:
        return HTMLResponse(
            _result_page(
                status.status,
                payment_id,
                error="Не удалось доставить webhook. Нажмите действие ещё раз.",
                retry_outcome=outcome,
            ),
            status_code=502,
        )

    return RedirectResponse(
        _return_url(
            store.get_return_url(payment_id),
            status.status,
            payment_id,
        ),
        status_code=303,
    )


async def complete_payment(payment_id: str, outcome: str):
    status = await _get_status_or_404(payment_id)
    if status.status == "pending":
        store.set_payment_status(
            payment_id,
            "paid" if outcome == "succeeded" else "canceled",
        )
    elif status.status != ("paid" if outcome == "succeeded" else "canceled"):
        raise HTTPException(status_code=409, detail="Payment is already finalized")
    return await store.get_payment_status(payment_id=payment_id)


async def _get_status_or_404(payment_id: str):
    try:
        return await store.get_payment_status(payment_id=payment_id)
    except YooKassaValidationError as exc:
        raise HTTPException(status_code=404, detail="Payment not found") from exc


def _status_response(status) -> dict:
    return {
        "id": status.provider_payment_id,
        "status": status.status,
        "amount": str(Decimal(str(status.amount)).quantize(Decimal("0.01"))),
        "currency": status.currency,
        "created_at": status.created_at,
        "metadata": status.metadata,
        "confirmation_url": (
            f"{config.mock_payment_public_url}/pay/{status.provider_payment_id}"
            if status.status == "pending"
            else None
        ),
    }


def _webhook_payload(status, event: str) -> dict:
    provider_status = "succeeded" if event == "payment.succeeded" else "canceled"
    return {
        "type": "notification",
        "event": event,
        "object": {
            "id": status.provider_payment_id,
            "status": provider_status,
            "amount": {
                "value": str(
                    Decimal(str(status.amount)).quantize(Decimal("0.01"))
                ),
                "currency": status.currency,
            },
            "created_at": status.created_at,
            "test": True,
            "paid": provider_status == "succeeded",
            "refundable": False,
            "metadata": status.metadata,
        },
    }


def _result_page(
    status: str,
    payment_id: str,
    *,
    error: str | None = None,
    retry_outcome: str | None = None,
) -> str:
    labels = {
        "paid": "Оплата прошла успешно",
        "canceled": "Платёж отменён",
        "pending": "Платёж ожидает оплаты",
    }
    message = html.escape(error or labels.get(status, "Статус платежа обновлён"))
    retry = ""
    if retry_outcome:
        safe_id = html.escape(payment_id, quote=True)
        retry = (
            f'<form method="post" action="/pay/{safe_id}/{retry_outcome}">'
            '<button type="submit">Повторить</button></form>'
        )
    return (
        "<!doctype html><html lang=\"ru\"><meta charset=\"utf-8\">"
        f"<title>Тестовая оплата</title><h1>{message}</h1>{retry}</html>"
    )


def _return_url(return_url: str, status: str, payment_id: str) -> str:
    parts = urlsplit(return_url)
    query = dict(parse_qsl(parts.query))
    query.update({"payment_id": payment_id, "status": status})
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


async def _send_webhook(event: str, payload: dict) -> None:
    _require_mock_environment()
    last_error: httpx.HTTPError | None = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(
                    config.mock_provider_webhook_url,
                    json=payload,
                    headers={
                        "X-Mock-Provider-Secret": config.mock_provider_webhook_secret,
                    },
                )
                response.raise_for_status()
            return
        except httpx.HTTPError as exc:
            last_error = exc
            if attempt < 2:
                await asyncio.sleep(0.25 * (2**attempt))
    if last_error is None:
        raise RuntimeError("Webhook delivery failed without an exception")
    raise last_error


@app.exception_handler(HTTPException)
async def http_error_response(_: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
