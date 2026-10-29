"""Кастомные исключения для Billing Service"""
from typing import Any


class OnboardingAPIError(Exception):
    """Базовое исключение для ошибок Onboarding API"""
    status_code = 500
    error_code = "onboarding_error"
    default_message = "Onboarding API error"
    
    def __init__(self, message: str | None = None, *, details: Any = None) -> None:
        self.message = message or self.default_message
        self.details = details
        super().__init__(self.message)


# ==================== 404 Errors ====================

class OnboardingSessionNotFoundError(OnboardingAPIError):
    """Онбординг сессия не найдена"""
    status_code = 404
    error_code = "session_not_found"
    default_message = "Onboarding session not found"


class PaymentNotFoundError(OnboardingAPIError):
    """Платёж не найден"""
    status_code = 404
    error_code = "payment_not_found"
    default_message = "Payment not found"


class OnboardingOwnershipError(OnboardingAPIError):
    """Онбординг-сессия принадлежит другому пользователю"""
    status_code = 403
    error_code = "forbidden"
    default_message = "Onboarding session belongs to another user"


class BusinessAccountConflictError(OnboardingAPIError):
    """Внешний бизнес или бот уже связан с другим аккаунтом."""
    status_code = 409
    error_code = "business_account_conflict"
    default_message = "Business or Telegram bot is already linked to another account"


class ActiveSubscriptionPlanConflictError(OnboardingAPIError):
    """Выбранный тариф отличается от тарифа действующей подписки."""
    status_code = 409
    error_code = "active_subscription_plan_conflict"
    default_message = "The business already has an active subscription with a different plan"


# ==================== 409 Errors ====================

class OnboardingSessionAlreadyExistsError(OnboardingAPIError):
    """Онбординг сессия уже существует"""
    status_code = 409
    error_code = "session_already_exists"
    default_message = "Onboarding session already exists for this user"


class InvalidOnboardingStatusError(OnboardingAPIError):
    """Неправильный статус онбординга для операции"""
    status_code = 409
    error_code = "invalid_status"
    default_message = "Invalid onboarding status for this operation"


# ==================== 422 Errors ====================

class InvalidWorkingHoursError(OnboardingAPIError):
    """Некорректные рабочие часы"""
    status_code = 422
    error_code = "invalid_working_hours"
    default_message = "Invalid working hours: end time must be after start time"


class InvalidBotTokenError(OnboardingAPIError):
    """Невалидный Telegram bot token"""
    status_code = 422
    error_code = "invalid_bot_token"
    default_message = "Invalid Telegram bot token"


class InvalidPlanError(OnboardingAPIError):
    """Невалидный тарифный план"""
    status_code = 422
    error_code = "invalid_plan"
    default_message = "Invalid subscription plan"


# ==================== 502 Errors (External Services) ====================

class BackendServiceError(OnboardingAPIError):
    """Ошибка Main Backend сервиса"""
    status_code = 502
    error_code = "backend_service_error"
    default_message = "Failed to communicate with Main Backend service"


class GatewayServiceError(OnboardingAPIError):
    """Ошибка Gateway сервиса"""
    status_code = 502
    error_code = "gateway_service_error"
    default_message = "Failed to communicate with Gateway service"


class BotAlreadyRegisteredError(OnboardingAPIError):
    """Telegram-бот уже зарегистрирован в Gateway"""
    status_code = 409
    error_code = "bot_already_registered"
    default_message = "Telegram bot is already registered"


class PaymentServiceError(OnboardingAPIError):
    """Ошибка платёжного сервиса (YooKassa)"""
    status_code = 502
    error_code = "payment_service_error"
    default_message = "Failed to communicate with payment service"


class BusinessCreationError(OnboardingAPIError):
    """Ошибка создания бизнеса"""
    status_code = 502
    error_code = "business_creation_failed"
    default_message = "Failed to create business in Main Backend"


class BotRegistrationError(OnboardingAPIError):
    """Ошибка регистрации бота"""
    status_code = 502
    error_code = "bot_registration_failed"
    default_message = "Failed to register bot in Gateway"


class BusinessActivationError(OnboardingAPIError):
    """Ошибка активации бизнеса"""
    status_code = 502
    error_code = "business_activation_failed"
    default_message = "Failed to activate business"


class BotActivationError(OnboardingAPIError):
    """Ошибка активации бота"""
    status_code = 502
    error_code = "bot_activation_failed"
    default_message = "Failed to activate bot"


# ==================== 503 Errors ====================

class OnboardingDatabaseError(OnboardingAPIError):
    """Ошибка базы данных"""
    status_code = 503
    error_code = "database_unavailable"
    default_message = "Database is currently unavailable"


# ==================== Payment Errors ====================

class PaymentCreationError(OnboardingAPIError):
    """Ошибка создания платежа"""
    status_code = 502
    error_code = "payment_creation_failed"
    default_message = "Failed to create payment"


class PaymentFailedError(OnboardingAPIError):
    """Провайдер отклонил или отменил платёж"""
    status_code = 402
    error_code = "payment_failed"
    default_message = "Payment was declined"


class PaymentProcessingError(OnboardingAPIError):
    """Не удалось получить окончательный статус платежа"""
    status_code = 503
    error_code = "payment_processing_error"
    default_message = "Payment status is not available yet"


class PaymentAlreadyProcessedError(OnboardingAPIError):
    """Платёж уже обработан"""
    status_code = 409
    error_code = "payment_already_processed"
    default_message = "Payment has already been processed"


class PaymentIdempotencyConflictError(OnboardingAPIError):
    """Idempotency key was reused for a different payment operation."""
    status_code = 409
    error_code = "idempotency_conflict"
    default_message = "Idempotency key was already used for a different payment"


class InvalidPaymentStatusError(OnboardingAPIError):
    """Неправильный статус платежа"""
    status_code = 409
    error_code = "invalid_payment_status"
    default_message = "Invalid payment status for this operation"
