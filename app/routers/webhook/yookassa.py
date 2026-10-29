import ipaddress
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request

from app.config.onboarding_config import config
from app.routers.internal.onboarding import get_onboarding_service
from app.schemas.payment import YooKassaWebhook
from app.services.onboarding import OnboardingService
from app.repositories.payment import PaymentRepository
from app.clients.payment.factory import get_payment_client
from app.services.payment import PaymentService
from app.exceptions.custom_exceptions import BusinessActivationError, BotActivationError
from app.utils.logger import logger

yookassa_router = APIRouter(
    prefix="/webhooks",
    tags=["webhooks"]
)

def verify_yookassa_ip(request: Request) -> None:
    """
    Проверяет адрес YooKassa из Cloudflare-заголовка или адрес прямого клиента.

    CF-Connecting-IP следует доверять только если API origin недоступен в обход
    Cloudflare Tunnel.
    """
    if not config.yookassa_webhook_ips:
        raise HTTPException(status_code=500, detail="YooKassa webhook IPs not configured")

    client_ip = request.headers.get("CF-Connecting-IP")
    if client_ip is None and request.client is not None:
        client_ip = request.client.host
    if client_ip is None:
        raise HTTPException(status_code=403, detail="Forbidden: Client IP is unavailable")

    try:
        address = ipaddress.ip_address(client_ip.strip())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Forbidden: Invalid client IP") from exc

    try:
        networks = [
            ipaddress.ip_network(entry, strict=False)
            for entry in config.yookassa_webhook_ips
        ]
    except ValueError as exc:
        logger.exception("Invalid IP network in YOOKASSA_WEBHOOK_IPS")
        raise HTTPException(
            status_code=500,
            detail="Invalid YooKassa webhook IP configuration",
        ) from exc

    if not any(
        address.version == network.version and address in network
        for network in networks
    ):
        raise HTTPException(status_code=403, detail="Forbidden: Invalid IP address")


@yookassa_router.post("/yookassa", dependencies=[Depends(verify_yookassa_ip)])
async def yookassa_webhook(
    data: YooKassaWebhook,
    onboarding_service: OnboardingService = Depends(get_onboarding_service),
) -> dict:
    """
    Webhook endpoint для получения уведомлений от YooKassa
    
    Обрабатывает события:
    - payment.succeeded: успешная оплата
    - payment.canceled: отмена оплаты
    - payment.waiting_for_capture: ожидание подтверждения    
    """
    return await _process_payment_webhook(data, onboarding_service)


@yookassa_router.post("/mock")
async def mock_payment_webhook(
    request: Request,
    data: YooKassaWebhook,
    onboarding_service: OnboardingService = Depends(get_onboarding_service),
) -> dict:
    if (
        config.app_env not in {"development", "test"}
        or config.payment_provider != "mock"
    ):
        raise HTTPException(status_code=404, detail="Not found")
    if not config.mock_provider_webhook_secret:
        raise HTTPException(status_code=503, detail="Mock webhook is not configured")
    supplied_secret = request.headers.get("X-Mock-Provider-Secret", "")
    if not secrets.compare_digest(
        supplied_secret,
        config.mock_provider_webhook_secret,
    ):
        raise HTTPException(status_code=401, detail="Unauthorized")

    return await _process_payment_webhook(data, onboarding_service)


async def _process_payment_webhook(
    data: YooKassaWebhook,
    onboarding_service: OnboardingService,
) -> dict:
    payment_repo = PaymentRepository(onboarding_service.session)
    payment_service = PaymentService(payment_repo, get_payment_client())

    # Достаем объект платежа
    payment_object = data.get_payment_object()

    if not payment_object:
        raise HTTPException(status_code=400, detail="Invalid payment object in webhook data")

    if not await payment_service.verify_payment_data(payment_object):
        raise HTTPException(status_code=400, detail="Payment data verification failed")

    if data.event == "payment.succeeded":
        try:
            await onboarding_service.handle_payment_success(payment_object.id)
        except (BusinessActivationError, BotActivationError) as exc:
            payment = await payment_repo.get_by_provider_payment_id(
                payment_object.id
            )
            if payment is not None and payment.payment_type == "renewal":
                raise
            logger.warning(
                "Payment %s was recorded, but activation failed; "
                "the bot was notified and can retry: %s",
                payment_object.id,
                exc,
            )
    elif data.event == "payment.canceled":
        await onboarding_service.handle_payment_canceled(payment_object.id)

    return {"status": "ok"}