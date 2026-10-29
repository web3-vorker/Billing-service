from uuid import UUID
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.plans import Plan
from app.schemas.plan import PlanCreate, PlanUpdate


class PlanRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, data: PlanCreate) -> Plan:
        plan = Plan(**data.model_dump())
        self.session.add(plan)
        await self.session.flush()
        return plan

    async def get_by_id(self, plan_id: UUID) -> Plan | None:
        result = await self.session.execute(select(Plan).where(Plan.id == plan_id))
        return result.scalar_one_or_none()

    async def get_by_code(self, code: str) -> Plan | None:
        result = await self.session.execute(select(Plan).where(Plan.code == code))
        return result.scalar_one_or_none()

    async def get_by_identifier(self, identifier: str) -> Plan | None:
        normalized_identifier = identifier.casefold()
        for field in (Plan.code, Plan.name):
            result = await self.session.execute(
                select(Plan)
                .where(func.lower(field) == normalized_identifier)
                .limit(2)
            )
            matches = list(result.scalars().all())
            if len(matches) > 1:
                raise ValueError(
                    f"Plan identifier {identifier!r} matches multiple plans"
                )
            if matches:
                return matches[0]
        return None

    async def list_active(self) -> list[Plan]:
        result = await self.session.execute(
            select(Plan)
            .where(Plan.is_active.is_(True))
            .order_by(Plan.price, Plan.name, Plan.id)
        )
        return list(result.scalars().all())

    async def update(self, plan_id: UUID, data: PlanUpdate) -> Plan | None:
        values = data.model_dump(exclude_unset=True)
        if values:
            await self.session.execute(
                update(Plan)
                .where(Plan.id == plan_id)
                .values(**values)
            )
        return await self.get_by_id(plan_id)
