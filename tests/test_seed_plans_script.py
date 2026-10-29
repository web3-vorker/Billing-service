import argparse
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models import Base
from app.repositories.plan import PlanRepository
from scripts.seed_plans import parse_plan, seed_plans


@pytest_asyncio.fixture
async def db_session(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'seed-plans.db'}"
    )
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def test_parse_plan_reads_all_plan_fields() -> None:
    plan = parse_plan("starter|Базовый|990.00|rub|30")

    assert plan.code == "starter"
    assert plan.name == "Базовый"
    assert plan.price == Decimal("990.00")
    assert plan.currency == "RUB"
    assert plan.duration_days == 30
    assert plan.is_active is True


@pytest.mark.parametrize(
    "value",
    [
        "not-enough-fields",
        "starter|Базовый|not-a-price|RUB|30",
        "starter|Базовый|-1|RUB|30",
        "starter|Базовый|990|RUB|0",
    ],
)
def test_parse_plan_rejects_invalid_values(value: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        parse_plan(value)


@pytest.mark.asyncio
async def test_seed_plans_inserts_once_and_keeps_existing_plan(db_session) -> None:
    plan_data = parse_plan("starter|Базовый|990.00|RUB|30")

    created, skipped = await seed_plans(db_session, [plan_data])
    assert (created, skipped) == (1, 0)

    plan_data.price = Decimal("1990.00")
    created, skipped = await seed_plans(db_session, [plan_data])

    assert (created, skipped) == (0, 1)
    existing = await PlanRepository(db_session).get_by_code("starter")
    assert existing is not None
    assert existing.price == Decimal("990.00")


@pytest.mark.asyncio
async def test_seed_plans_rejects_duplicate_codes_in_invocation(db_session) -> None:
    plans = [
        parse_plan("starter|Базовый|990.00|RUB|30"),
        parse_plan("starter|Базовый другой|1990.00|RUB|30"),
    ]

    with pytest.raises(ValueError, match="must be unique"):
        await seed_plans(db_session, plans)
