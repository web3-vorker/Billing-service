"""Схемы для работы с подписками"""
from pydantic import BaseModel, ConfigDict
from uuid import UUID
from datetime import datetime


# Создание подписки
class SubscriptionCreate(BaseModel):
    business_account_id: UUID
    plan_id: UUID
    onboarding_id: UUID | None = None
    status: str = "pending"
    started_at: datetime | None = None
    current_period_start: datetime | None = None
    current_period_end: datetime | None = None
    auto_renew: bool = False


class SubscriptionUpdate(BaseModel):
    plan_id: UUID | None = None
    status: str | None = None
    started_at: datetime | None = None
    current_period_start: datetime | None = None
    current_period_end: datetime | None = None
    auto_renew: bool | None = None


# Response подписки
class SubscriptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    business_account_id: UUID
    plan_id: UUID
    onboarding_id: UUID | None = None
    status: str
    started_at: datetime | None = None
    current_period_start: datetime | None = None
    current_period_end: datetime | None = None
    auto_renew: bool = False
    created_at: datetime
    updated_at: datetime


# Статусы подписки
class SubscriptionStatus:
    ACTIVE = "active"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
