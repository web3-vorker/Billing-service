class YooKassaError(Exception):
    """Базовое исключение для YooKassa"""
    pass

class YooKassaNetworkError(YooKassaError):
    """Сетевые ошибки (timeout, connection)"""
    # Retry: ✅ да
    pass

class YooKassaAPIError(YooKassaError):
    """Ошибка API YooKassa (4xx, 5xx)"""
    def __init__(self, status_code: int, message: str, response: dict = None):
        self.status_code = status_code
        self.message = message
        self.response = response
        super().__init__(f"YooKassa API Error {status_code}: {message}")

class YooKassaAuthError(YooKassaError):
    """Ошибка аутентификации (401, 403)"""
    # Retry: ❌ нет
    pass

class YooKassaValidationError(YooKassaError):
    """Ошибка валидации параметров (400, 422)"""
    # Retry: ❌ нет
    pass

class YooKassaPaymentDeclined(YooKassaError):
    """Платёж отклонён (недостаточно средств, карта заблокирована)"""
    # Retry: ❌ нет
    pass

class YooKassaRateLimitError(YooKassaError):
    """Rate limit превышен (429)"""
    # Retry: ✅ да (с задержкой)
    pass

class YooKassaServiceUnavailable(YooKassaError):
    """Сервис временно недоступен (500, 502, 503, 504)"""
    # Retry: ✅ да
    pass