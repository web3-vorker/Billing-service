from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.schemas.plan import PlanResponse
from app.schemas.subscription import SubscriptionResponse


class BusinessAccountCreate(BaseModel):
    owner_user_id: UUID
    main_backend_business_id: int | None = None
    gateway_bot_id: int | None = None
    bot_tg_id: int | None = None
    bot_username: str | None = None
    business_name: str | None = None
    status: str = "provisioning"


class BusinessAccountUpdate(BaseModel):
    main_backend_business_id: int | None = None
    gateway_bot_id: int | None = None
    bot_tg_id: int | None = None
    bot_username: str | None = None
    business_name: str | None = None
    status: str | None = None


class BusinessAccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    owner_user_id: UUID
    main_backend_business_id: int | None = None
    gateway_bot_id: int | None = None
    bot_tg_id: int | None = None
    bot_username: str | None = None
    business_name: str | None = None
    status: str
    created_at: datetime
    updated_at: datetime


class BusinessAccountListResponse(BaseModel):
    business_accounts: list[BusinessAccountResponse]


class BusinessAccountDashboardResponse(BaseModel):
    business_count: int
    active_subscription_count: int
    next_subscription_end: datetime | None = None


class BusinessAccountDetailsResponse(BaseModel):
    business_account: BusinessAccountResponse
    subscription: SubscriptionResponse | None = None
    plan: PlanResponse | None = None
