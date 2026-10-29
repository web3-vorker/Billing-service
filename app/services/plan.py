from uuid import UUID
from app.models.plans import Plan
from app.repositories.plan import PlanRepository
from app.schemas.plan import PlanCreate, PlanUpdate


class PlanService:
    def __init__(self, repository: PlanRepository) -> None:
        self.repository = repository

    async def get_by_id(self, plan_id: UUID) -> Plan | None:
        return await self.repository.get_by_id(plan_id)

    async def get_by_code(self, code: str) -> Plan | None:
        return await self.repository.get_by_code(code)

    async def get_by_identifier(self, identifier: str) -> Plan | None:
        return await self.repository.get_by_identifier(identifier)

    async def list_active(self) -> list[Plan]:
        return await self.repository.list_active()

    async def create(self, data: PlanCreate) -> Plan:
        return await self.repository.create(data)

    async def update(self, plan_id: UUID, data: PlanUpdate) -> Plan | None:
        return await self.repository.update(plan_id, data)
