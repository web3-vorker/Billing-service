"""Ensure each onboarding session can create only one subscription."""

import asyncio

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from app.config.onboarding_config import config


CONSTRAINT_NAME = "uq_subscriptions_onboarding_id"


def upgrade(connection) -> None:
    inspector = inspect(connection)
    if "subscriptions" not in inspector.get_table_names():
        return

    existing_constraints = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints("subscriptions")
    }
    if CONSTRAINT_NAME in existing_constraints:
        return

    duplicates = connection.exec_driver_sql(
        """
        SELECT onboarding_id
        FROM subscriptions
        WHERE onboarding_id IS NOT NULL
        GROUP BY onboarding_id
        HAVING COUNT(*) > 1
        LIMIT 1
        """
    ).first()
    if duplicates is not None:
        raise RuntimeError(
            "Cannot add uq_subscriptions_onboarding_id: duplicate subscriptions "
            f"exist for onboarding_id {duplicates[0]}"
        )

    operations = Operations(MigrationContext.configure(connection))
    if connection.dialect.name == "sqlite":
        with operations.batch_alter_table("subscriptions") as batch:
            batch.create_unique_constraint(
                CONSTRAINT_NAME,
                ["onboarding_id"],
            )
    else:
        operations.create_unique_constraint(
            CONSTRAINT_NAME,
            "subscriptions",
            ["onboarding_id"],
        )


async def main() -> None:
    engine = create_async_engine(config.database_url)
    async with engine.begin() as connection:
        await connection.run_sync(upgrade)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
