"""HTTP Client для взаимодействия с Telegram Gateway сервисом"""
import httpx

from app.schemas.gateway import ActivateBotRequest, ActivateBotResponse, RegisterBotRequest, RegisterBotResponse, DeactivateBotRequest, DeactivateBotResponse
from app.config.onboarding_config import config
from app.utils.logger import logger


class GatewayClient:
    """
    HTTP Client для взаимодействия с Telegram Gateway сервисом
    
    Предоставляет методы для управления Telegram ботами через internal API.
    Использует аутентификацию через X-API-Key header.
    
    Gateway автоматически:
        - Валидирует bot_token через Telegram getMe API
        - Получает bot_tg_id и username
        - Сохраняет токен в зашифрованном виде
        - Запускает runtime для обработки сообщений
    
    Основные операции:
        - Регистрация бота с автоматическим запуском runtime
        - Активация бота
        - Деактивация бота
        - Получение списка активных ботов
    
    Attributes:
        _base_url: Базовый URL Gateway API
        _client: Асинхронный HTTP клиент httpx
        _httpx_timeout: Настройки таймаутов
        _headers: HTTP заголовки с API ключом
    """
    
    def __init__(
        self,
        base_url: str | None = None,
        timeout: httpx.Timeout | None = None
    ):
        """
        Инициализация Gateway клиента
        
        Args:
            base_url: URL Gateway API (по умолчанию из config)
            timeout: Кастомные таймауты httpx (опционально)
        """
        self._base_url = base_url or config.gateway_base_url
        self._client: httpx.AsyncClient | None = None
        self._httpx_timeout = timeout or httpx.Timeout(
            connect=10.0,
            read=180.0,
            write=30.0,
            pool=10.0,
        )
        if not config.billing_service_key:
            raise RuntimeError("BILLING_SERVICE_KEY is not configured")
        self._headers = {
            "X-API-Key": config.billing_service_key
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

    async def register_bot(self, data: RegisterBotRequest) -> RegisterBotResponse:
        """
        Зарегистрировать Telegram бота в Gateway
        
        Gateway выполняет следующие действия:
        1. Валидирует bot_token через Telegram API (getMe)
        2. Получает bot_tg_id и username
        3. Сохраняет токен в зашифрованном виде
        4. Связывает бота с бизнесом через api_key
        5. Создаёт запись со статусом pending
        6. Запускает runtime для обработки сообщений
        
        Args:
            data: Request с bot_token, api_key, owner_tg_id, timezone
            
        Returns:
            Response с bot_tg_id и статусом запуска runtime
            
        Raises:
            httpx.HTTPStatusError: При ошибках HTTP (4xx, 5xx)
            - 422: Невалидный bot_token
            - 409: Бот уже зарегистрирован
        """
        try:
            response = await self._client.post(
                "/internals/bots/registry",
                json=data.model_dump()
            )
            response.raise_for_status()
            result = response.json()
            
            return RegisterBotResponse(
                bot_tg_id=result["bot_tg_id"],
                bot_username=result.get("bot_username"),
                runtime_started=result.get("runtime_started", False),
                runtime_error=result.get("runtime_error")
            )
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP Error in register_bot: {e.response.text}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error in register_bot: {e}")
            raise

    async def activate_bot(self, data: ActivateBotRequest) -> ActivateBotResponse:
        """
        Активировать Telegram бота в Gateway
        
        Переводит бота из статуса pending в active.
        Вызывается после успешной оплаты.
        
        Args:
            data: Request с bot_token или bot_tg_id
            
        Returns:
            Response с подтверждением активации
            
        Raises:
            httpx.HTTPStatusError: При ошибках HTTP (4xx, 5xx)
            - 404: Бот не найден
        """
        try:
            response = await self._client.post(
                "/internals/bots/activate",
                json={
                    "bot_token": data.bot_token,
                    "bot_tg_id": data.bot_tg_id
                }
            )
            response.raise_for_status()
            result = response.json()
            
            return ActivateBotResponse(
                success=result.get("success", False),
                message=result.get("message", "")
            )
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP Error in activate_bot: {e.response.text}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error in activate_bot: {e}")
            raise

    async def deactivate_bot(self, data: DeactivateBotRequest) -> DeactivateBotResponse:
        """
        Деактивировать Telegram бота в Gateway
        
        Останавливает runtime и переводит бота в неактивный статус.
        Используется при отмене подписки или административных действиях.
        
        Args:
            data: Request с bot_token
            
        Returns:
            Response с подтверждением деактивации
            
        Raises:
            httpx.HTTPStatusError: При ошибках HTTP (4xx, 5xx)
            - 404: Бот не найден
        """
        try:
            response = await self._client.post(
                "/internals/bots/deactivate",
                json=data.model_dump(exclude_none=True)
            )
            response.raise_for_status()
            result = response.json()
            
            return DeactivateBotResponse(
                success=result.get("success", False),
                message=result.get("message", "")
            )
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP Error in deactivate_bot: {e.response.text}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error in deactivate_bot: {e}")
            raise

    async def get_active_bots(self) -> list[dict]:
        """
        Получить список всех активных ботов
        
        Возвращает список ботов со статусом active.
        Используется для мониторинга и отладки.
        
        Returns:
            Список словарей с данными активных ботов
            
        Raises:
            httpx.HTTPStatusError: При ошибках HTTP (4xx, 5xx)
        """
        try:
            response = await self._client.get("/internals/bots")
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError as e:
            logger.error(f"HTTP Error in get_active_bots: {e.response.text}")
            raise
        except Exception as e:
            logger.error(f"Unexpected error in get_active_bots: {e}")
            raise
