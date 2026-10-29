"""HTTP Client для взаимодействия с Main Backend сервисом"""
from datetime import datetime, timedelta, timezone
import httpx

from app.schemas.backend import BusinessStatusResponse, CreateBusinessRequest, CreateBusinessResponse, ActivateBusinessRequest, ActivateBusinessResponse, DeactivateBusinessRequest, DeactivateBusinessResponse
from app.config.onboarding_config import config
from app.utils.logger import logger


class BackendClient:
    """
    HTTP Client для взаимодействия с Main Backend сервисом
    
    Предоставляет методы для управления бизнесами через internal API.
    Использует аутентификацию через X-Onboarding-Service-Key header.
    
    Основные операции:
        - Создание бизнеса (с идемпотентностью через onboarding_id)
        - Активация бизнеса после оплаты
        - Деактивация бизнеса
        - Получение статуса бизнеса
    
    Attributes:
        _base_url: Базовый URL Main Backend API
        _client: Асинхронный HTTP клиент httpx
        _httpx_timeout: Настройки таймаутов
        _headers: HTTP заголовки с ключом аутентификации
    """
    
    def __init__(
            self,
            base_url: str | None = None,
            timeout: httpx.Timeout | None = None
        ):
        """
        Инициализация Backend клиента
        
        Args:
            base_url: URL Main Backend API (по умолчанию из config)
            timeout: Кастомные таймауты httpx (опционально)
        """
        self._base_url = base_url or config.backend_base_url
        self._client: httpx.AsyncClient | None = None
        self._httpx_timeout = timeout or httpx.Timeout(
            connect=10.0,
            read=180.0,
            write=30.0,
            pool=10.0,
        )
        self._headers = {
            "X-Onboarding-Service-Key": config.billing_service_key
        }

    async def __aenter__(self):
        """Инициализация HTTP клиента при входе в async context manager"""
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._httpx_timeout,
                headers=self._headers
            )
        return self

    async def __aexit__(self, exc_type, exc, tb):
        """Закрытие HTTP клиента при выходе из async context manager"""
        if self._client:
            await self._client.aclose()

    async def create_business(self, data: CreateBusinessRequest) -> CreateBusinessResponse:
        """
        Создать бизнес в Main Backend
        
        Создаёт новый бизнес со статусом is_active=false.
        Идемпотентная операция: повторный запрос с тем же onboarding_id
        вернёт существующий бизнес.
        
        Args:
            data: Данные для создания бизнеса (название, часы работы, тариф)
            
        Returns:
            Response с business_id и api_key для доступа к бизнесу
            
        Raises:
            httpx.HTTPStatusError: При ошибках HTTP (4xx, 5xx)
        """
        try:
            result = await self._client.post(
                "/internal/onboarding/businesses",
                json=data.model_dump(mode="json"),
            )
            result.raise_for_status()
            result = result.json()
            return CreateBusinessResponse(business_id=result["business_id"], api_key=result["api_key"])
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP Error in create_business: {e}")
            raise

    async def activate_business(self, data: ActivateBusinessRequest) -> ActivateBusinessResponse:
        """
        Активировать бизнес после успешной оплаты
        
        Устанавливает is_active=true и создаёт/обновляет подписку.
        Вызывается после успешной оплаты тарифа.
        
        Args:
            data: Request с business_id для активации
            
        Returns:
            Response с подтверждением активации и временем активации
            
        Raises:
            httpx.HTTPStatusError: При ошибках HTTP (4xx, 5xx)
        """
        try:
            payload = data.model_dump(
                mode="json",
                exclude={"business_id"},
                exclude_none=True,
            )
            if data.subscription_expires_at is not None:
                expires_at = data.subscription_expires_at
                if expires_at.tzinfo is not None:
                    expires_at = expires_at.astimezone(timezone.utc).replace(
                        tzinfo=None
                    )
                payload["subscription_expires_at"] = expires_at.isoformat()

            result = await self._client.post(
                f"/internal/onboarding/businesses/{data.business_id}/activate",
                json=payload,
            )
            result.raise_for_status()
            result = result.json()
            activated_at = result.get("subscription_expires_at") or datetime.utcnow().isoformat()
            return ActivateBusinessResponse(
                business_id=result["business_id"],
                is_active=result.get("is_active", True),
                activated_at=activated_at,
            )
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP Error in activate_business: {e}")
            raise

    async def deactivate_business(self, data: DeactivateBusinessRequest) -> DeactivateBusinessResponse:
        """
        Деактивировать бизнес
        
        Устанавливает is_active=false. Используется при отмене подписки
        или административных действиях.
        
        Args:
            data: Request с business_id для деактивации
            
        Returns:
            Response с подтверждением деактивации
            
        Raises:
            httpx.HTTPStatusError: При ошибках HTTP (4xx, 5xx)
        """
        try:
            result = await self._client.post(f"/internal/onboarding/businesses/{data.business_id}/deactivate")
            result.raise_for_status()
            result = result.json()
            return DeactivateBusinessResponse(result["business_id"], result["is_active"])
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP Error in deactivate_business: {e}")
            raise

    async def get_business_status(self, business_id: int) -> BusinessStatusResponse:
        """
        Получить статус бизнеса
        
        Возвращает текущий статус бизнеса (active/pending).
        
        Args:
            business_id: ID бизнеса
            
        Returns:
            Response со статусом бизнеса
            
        Raises:
            httpx.HTTPStatusError: При ошибках HTTP (4xx, 5xx)
        """
        try:
            result = await self._client.get(f"/internal/onboarding/businesses/{business_id}")
            result.raise_for_status()
            result = result.json()
            return BusinessStatusResponse(status=result["status"])
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP Error in get business status: {e}")
            raise
