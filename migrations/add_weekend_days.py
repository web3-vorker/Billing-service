"""Add persisted business weekend days to onboarding sessions."""

import asyncio

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import JSON, Column, inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config.onboarding_config import config


def upgrade(connection) -> None:
    inspector = inspect(connection)
    if "onboarding_sessions" not in inspector.get_table_names():
        return

    columns = {
        column["name"]
        for column in inspector.get_columns("onboarding_sessions")
    }
    if "weekend_days" in columns:
        return

    operations = Operations(MigrationContext.configure(connection))
    operations.add_column(
        "onboarding_sessions",
        Column(
            "weekend_days",
            JSON(),
            nullable=False,
            server_default=text("'[]'"),
        ),
    )


async def main() -> None:
    engine = create_async_engine(config.database_url)
    async with engine.begin() as connection:
        await connection.run_sync(upgrade)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
