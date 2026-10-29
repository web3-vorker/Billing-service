"""Select and cache the configured payment provider client."""

from app.clients.payment.payment_client import PaymentClient
from app.config.onboarding_config import config


_payment_client: PaymentClient | None = None


def get_payment_client() -> PaymentClient:
    global _payment_client
    if _payment_client is not None:
        return _payment_client

    if config.payment_provider == "yookassa":
        from app.clients.payment.yookassa import YooKassaClient

        _payment_client = YooKassaClient()
    elif config.payment_provider == "mock":
        if config.app_env not in {"development", "test"}:
            raise RuntimeError(
                "The mock payment provider is only allowed when APP_ENV is "
                "'development' or 'test'"
            )
        from app.clients.payment.http_mock import MockPaymentProviderClient

        _payment_client = MockPaymentProviderClient(
            api_url=config.mock_payment_api_url,
        )
    else:
        raise ValueError(
            f"Unsupported PAYMENT_PROVIDER: {config.payment_provider!r}"
        )

    return _payment_client
