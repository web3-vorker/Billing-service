from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class PlanCreate(BaseModel):
    code: str
    name: str
    price: Decimal
    currency: str = "RUB"
    duration_days: int | None = None
    is_active: bool = True


class PlanUpdate(BaseModel):
    code: str | None = None
    name: str | None = None
    price: Decimal | None = None
    currency: str | None = None
    duration_days: int | None = None
    is_active: bool | None = None


class PlanResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    name: str
    price: Decimal
    currency: str
    duration_days: int | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime
