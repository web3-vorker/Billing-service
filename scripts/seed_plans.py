"""Add missing tariff plans to the configured database."""

import argparse
import asyncio
from decimal import Decimal, InvalidOperation

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import initialize_sqlite_database, new_session
from app.repositories.plan import PlanRepository
from app.schemas.plan import PlanCreate


def parse_plan(value: str) -> PlanCreate:
    parts = value.split("|")
    if len(parts) != 5:
        raise argparse.ArgumentTypeError(
            "Plan must be CODE|NAME|PRICE|CURRENCY|DURATION_DAYS"
        )

    code, name, raw_price, currency, raw_duration = (
        part.strip() for part in parts
    )
    try:
        price = Decimal(raw_price)
        duration_days = int(raw_duration)
        plan = PlanCreate(
            code=code,
            name=name,
            price=price,
            currency=currency.upper(),
            duration_days=duration_days,
        )
    except (InvalidOperation, ValueError, ValidationError) as exc:
        raise argparse.ArgumentTypeError(
            f"Invalid plan definition {value!r}: {exc}"
        ) from exc

    if not code or not name:
        raise argparse.ArgumentTypeError("Plan code and name cannot be empty")
    if price < 0:
        raise argparse.ArgumentTypeError("Plan price cannot be negative")
    if duration_days <= 0:
        raise argparse.ArgumentTypeError("Plan duration must be greater than zero")

    return plan


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Insert plans that do not exist yet. Existing plan codes are left unchanged."
        )
    )
    parser.add_argument(
        "--plan",
        action="append",
        type=parse_plan,
        required=True,
        metavar="CODE|NAME|PRICE|CURRENCY|DAYS",
        help=(
            "Plan to insert; repeat the option for multiple plans, for example "
            '"basic|Базовый|990.00|RUB|30"'
        ),
    )
    return parser


async def seed_plans(
    session: AsyncSession,
    plans: list[PlanCreate],
) -> tuple[int, int]:
    codes = [plan.code for plan in plans]
    if len(codes) != len(set(codes)):
        raise ValueError("Plan codes in one invocation must be unique")

    repository = PlanRepository(session)
    created = 0
    skipped = 0

    for plan_data in plans:
        existing = await repository.get_by_code(plan_data.code)
        if existing is not None:
            print(f"Skipped existing plan: {plan_data.code}")
            skipped += 1
            continue

        await repository.create(plan_data)
        print(f"Added plan: {plan_data.code}")
        created += 1

    await session.commit()
    return created, skipped


async def main() -> None:
    args = create_parser().parse_args()
    await initialize_sqlite_database()
    async with new_session() as session:
        created, skipped = await seed_plans(session, args.plan)
    print(f"Done. Added: {created}; skipped existing: {skipped}.")


if __name__ == "__main__":
    asyncio.run(main())
