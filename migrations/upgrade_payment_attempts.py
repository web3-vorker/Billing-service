"""Upgrade the payment table to support multiple attempts per onboarding session."""

import asyncio

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, String, TIMESTAMP, inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config.onboarding_config import config


ACTIVE_ATTEMPTS_INDEX = "uq_payments_one_active_per_onboarding"
ACTIVE_ATTEMPTS_PREDICATE = "status IN ('pending', 'processing')"


def upgrade(connection) -> None:
    operations = Operations(MigrationContext.configure(connection))
    inspector = inspect(connection)
    existing_columns = {
        column["name"] for column in inspector.get_columns("payments")
    }
    existing_indexes = {
        index["name"] for index in inspector.get_indexes("payments")
    }

    if connection.dialect.name == "sqlite":
        unique_constraints = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("payments")
        }
        with operations.batch_alter_table("payments") as batch:
            if "uq_payment_onboarding_id" in unique_constraints:
                batch.drop_constraint("uq_payment_onboarding_id", type_="unique")
            if "confirmation_url" not in existing_columns:
                batch.add_column(Column("confirmation_url", String(), nullable=True))
            if "updated_at" not in existing_columns:
                batch.add_column(
                    Column(
                        "updated_at",
                        TIMESTAMP(),
                        nullable=False,
                        server_default=text("CURRENT_TIMESTAMP"),
                    )
                )
    else:
        if "uq_payment_onboarding_id" in {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("payments")
        }:
            operations.drop_constraint(
                "uq_payment_onboarding_id",
                "payments",
                type_="unique",
            )
        if "confirmation_url" not in existing_columns:
            operations.add_column(
                "payments",
                Column("confirmation_url", String(), nullable=True),
            )
        if "updated_at" not in existing_columns:
            operations.add_column(
                "payments",
                Column(
                    "updated_at",
                    TIMESTAMP(),
                    nullable=False,
                    server_default=text("CURRENT_TIMESTAMP"),
                ),
            )

    if ACTIVE_ATTEMPTS_INDEX not in existing_indexes:
        operations.create_index(
            ACTIVE_ATTEMPTS_INDEX,
            "payments",
            ["onboarding_id"],
            unique=True,
            postgresql_where=text(ACTIVE_ATTEMPTS_PREDICATE),
            sqlite_where=text(ACTIVE_ATTEMPTS_PREDICATE),
        )


async def main() -> None:
    engine = create_async_engine(config.database_url)
    async with engine.connect() as connection:
        is_sqlite = connection.dialect.name == "sqlite"
        if is_sqlite:
            await connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            await connection.commit()

        async with connection.begin():
            await connection.run_sync(upgrade)

        if is_sqlite:
            await connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            await connection.commit()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
