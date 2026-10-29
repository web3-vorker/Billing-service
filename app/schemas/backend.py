"""Схемы для взаимодействия с Main Backend"""
from datetime import datetime
from pydantic import BaseModel, Field
from uuid import UUID


# Request для создания бизнеса
class CreateBusinessRequest(BaseModel):
    onboarding_id: UUID = Field(..., description="UUID для идемпотентности")
    owner_tg_id: int = Field(..., description="Telegram ID владельца")
    name: str = Field(..., description="Название бизнеса")
    working_hours_start: str = Field(..., description="Начало рабочего дня (HH:MM)")
    working_hours_end: str = Field(..., description="Конец рабочего дня (HH:MM)")
    break_start: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$", description="Начало перерыва")
    break_end: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$", description="Конец перерыва")
    weekend_days: list[int] = Field(default_factory=list, description="Выходные дни")
    subscription_plan: str = Field(default="Base", min_length=1, max_length=32, description="План подписки")


# Response от Main Backend
class CreateBusinessResponse(BaseModel):
    business_id: int = Field(..., description="ID созданного бизнеса")
    api_key: str = Field(..., description="API ключ для бизнеса")


# Request для активации бизнеса
class ActivateBusinessRequest(BaseModel):
    business_id: int = Field(..., description="ID бизнеса для активации")
    subscription_plan: str | None = Field(default=None, min_length=1, max_length=32, description="План подписки")
    subscription_expires_at: datetime | None = Field(default=None, description="Дата истечения подписки")


# Response активации бизнеса
class ActivateBusinessResponse(BaseModel):
    business_id: int
    is_active: bool
    activated_at: str


# Request для активации бизнеса
class DeactivateBusinessRequest(BaseModel):
    business_id: int = Field(..., description="ID бизнеса для деактивации")


# Response активации бизнеса
class DeactivateBusinessResponse(BaseModel):
    business_id: int
    is_active: bool


class BusinessStatusResponse(BaseModel):
    status: str