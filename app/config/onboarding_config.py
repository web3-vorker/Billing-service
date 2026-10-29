import asyncio
from dataclasses import dataclass
from dotenv import load_dotenv
import os

import httpx

load_dotenv()


@dataclass
class Config:
    """Onboarding configuration"""

    # Database
    database_url: str

    # API Keys
    billing_service_key: str

    @property
    def onboarding_service_key(self) -> str:
        return self.billing_service_key

    @onboarding_service_key.setter
    def onboarding_service_key(self, value: str) -> None:
        self.billing_service_key = value

    # Payment provider
    app_env: str
    payment_provider: str
    mock_payment_api_url: str
    mock_payment_public_url: str
    mock_provider_webhook_secret: str
    mock_provider_webhook_url: str

    # Gateway
    gateway_url: str
    gateway_base_url: str

    # Backend
    backend_base_url: str

    # Redis
    redis_host: str
    redis_port: int

    # YooKassa
    yookassa_shop_id: str
    yookassa_secret_key: str
    yookassa_webhook_ips: list[str]

    # Timezone
    timezone_offset: int  # Смещение от UTC в часах (например, 3 для UTC+3)

    # CORS settings
    cors_origins: list[str]
    cors_methods: list[str]
    cors_headers: list[str]
    cors_credentials: bool

    # Logging settings
    log_level: str  # Уровень логирования (DEBUG, INFO, WARNING, ERROR, CRITICAL)
    log_file_path: str  # Путь к файлу логов
    log_json_format: bool  # Использовать JSON формат для логов

    # Exceptions
    retryable_status_codes: set[int]
    retryable_exceptions: tuple

    @classmethod
    def from_env(cls) -> "Config":
        """Create config from environment variables"""
        return cls(
            # Database
            database_url=os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./dev.db"),

            # API
            billing_service_key=os.getenv("BILLING_SERVICE_KEY") or os.getenv("ONBOARDING_SERVICE_KEY", ""),
            app_env=os.getenv("APP_ENV", "production").lower(),
            payment_provider=os.getenv("PAYMENT_PROVIDER", "yookassa").lower(),
            mock_payment_api_url=os.getenv(
                "MOCK_PAYMENT_API_URL", "http://127.0.0.1:8010"
            ).rstrip("/"),
            mock_payment_public_url=os.getenv(
                "MOCK_PAYMENT_PUBLIC_URL", "http://localhost:8010"
            ).rstrip("/"),
            mock_provider_webhook_secret=os.getenv(
                "MOCK_PROVIDER_WEBHOOK_SECRET", ""
            ),
            mock_provider_webhook_url=os.getenv(
                "MOCK_PROVIDER_WEBHOOK_URL",
                "http://127.0.0.1:8001/webhooks/mock",
            ),

            # Gateway
            gateway_url=os.getenv("GATEWAY_URL", "http://localhost:8005"),
            gateway_base_url=os.getenv("GATEWAY_BASE_URL", "http://localhost:8005"),

            # Backend
            backend_base_url=os.getenv("BACKEND_BASE_URL", "http://localhost:8000"),

            # Redis
            redis_host=os.getenv("REDIS_HOST", "127.0.0.1"),
            redis_port=int(os.getenv("REDIS_PORT", "6379")),

            # YooKassa
            yookassa_shop_id=os.getenv("YOOKASSA_SHOP_ID", ""),
            yookassa_secret_key=os.getenv("YOOKASSA_SECRET_KEY", ""),
            yookassa_webhook_ips=[ip.strip() for ip in os.getenv("YOOKASSA_WEBHOOK_IPS", "").split(",") if ip.strip()],

            # Timezone (по умолчанию UTC+3 для России/Москвы)
            timezone_offset=int(os.getenv("TIMEZONE_OFFSET", "3")),

            # CORS settings
            cors_origins=["*"],
            cors_methods=["*"],
            cors_headers=["*"],
            cors_credentials=True,
            
            # Logging settings
            log_level=os.getenv("LOG_LEVEL", "INFO"),
            log_file_path=os.getenv("LOG_FILE_PATH", "logs/app.log"),
            log_json_format=os.getenv("LOG_JSON_FORMAT", "true").lower() == "true",

            # Exceptions
            retryable_status_codes={429, 502, 503, 504},
            retryable_exceptions=(asyncio.TimeoutError, httpx.ConnectError, httpx.HTTPError)

        )


# Global config instance
config = Config.from_env()
