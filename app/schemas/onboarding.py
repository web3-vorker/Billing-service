"""Схемы для работы с онбординг сессиями"""
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from uuid import UUID
from typing import Optional
from datetime import datetime, time


# Данные запроса API для создания onboarding-сессии.
class OnboardingSessionRequest(BaseModel):
    owner_tg_id: int = Field(..., description="Telegram ID пользователя")
    business_name: str = Field(..., description="Название бизнеса")
    working_hours_start: time = Field(..., description="Начало рабочего дня")
    working_hours_end: time = Field(..., description="Конец рабочего дня")
    weekend_days: list[int] = Field(default_factory=list, description="Выходные дни (0=Пн, 6=Вс)")
    plan: str = Field(..., description="Выбранный тариф")
    username: str | None = Field(default=None, description="Telegram username")
    first_name: str | None = Field(default=None, description="Имя пользователя")
    last_name: str | None = Field(default=None, description="Фамилия пользователя")
    
    @field_validator('working_hours_end')
    @classmethod
    def validate_working_hours(cls, v: time, info) -> time:
        """Проверяет что working_hours_end > working_hours_start"""
        if 'working_hours_start' in info.data:
            start = info.data['working_hours_start']
            if v <= start:
                raise ValueError('End time must be after start time')
        return v

    @field_validator("weekend_days")
    @classmethod
    def validate_weekend_days(cls, value: list[int]) -> list[int]:
        if any(day < 0 or day > 6 for day in value):
            raise ValueError("weekend_days must contain values from 0 to 6")
        return sorted(set(value))


# Данные для создания ORM-модели onboarding-сессии.
class OnboardingSessionCreate(BaseModel):
    user_id: UUID | None = None
    business_account_id: UUID | None = None
    owner_tg_id: int
    business_name: str
    working_hours_start: time
    working_hours_end: time
    weekend_days: list[int] = Field(default_factory=list)
    plan: str
    status: str = "CREATED"
    current_step: str | None = None


class OnboardingProvisionRequest(BaseModel):
    bot_token: SecretStr = Field(..., description="Токен подключаемого Telegram-бота")
    bot_tg_id: int = Field(..., gt=0, description="Telegram ID подключаемого бота")


# Обновление онбординг сессии
class OnboardingSessionUpdate(BaseModel):
    user_id: Optional[UUID] = None
    business_account_id: Optional[UUID] = None
    business_name: Optional[str] = None
    working_hours_start: Optional[time] = None
    working_hours_end: Optional[time] = None
    weekend_days: Optional[list[int]] = None
    plan: Optional[str] = None
    status: Optional[str] = None
    current_step: Optional[str] = None
    business_id: Optional[int] = None
    bot_id: Optional[int] = None
    payment_id: Optional[UUID] = None
    completed_at: Optional[datetime] = None


# Response онбординг сессии
class OnboardingSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID | None = None
    business_account_id: UUID | None = None
    owner_tg_id: int
    business_name: str
    working_hours_start: time
    working_hours_end: time
    weekend_days: list[int] = Field(default_factory=list)
    plan: str
    status: str
    current_step: str | None = None
    business_id: Optional[int] = None
    bot_id: Optional[int] = None
    payment_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    completed_at: Optional[datetime] = None


# Статусы онбординга согласно PLAN.md
class OnboardingStatus:
    CREATED = "CREATED"
    COLLECTING_DATA = "COLLECTING_DATA"
    WAITING_BOT_TOKEN = "WAITING_BOT_TOKEN"
    CREATING_BUSINESS = "CREATING_BUSINESS"
    REGISTERING_BOT = "REGISTERING_BOT"
    WAITING_PAYMENT = "WAITING_PAYMENT"
    ACTIVATING = "ACTIVATING"
    COMPLETED = "COMPLETED"
    CANCELED = "CANCELED"  # Пользователь отменил оплату
    FAILED = "FAILED"  # Техническая ошибка в процессе онбординга


# Retry запрос
class OnboardingRetryRequest(BaseModel):
    onboarding_id: UUID = Field(..., description="ID онбординг сессии для повтора")
