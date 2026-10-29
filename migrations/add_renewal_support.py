"""Add durable renewal application records and active-payment uniqueness."""

import asyncio

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, ForeignKey, String, inspect, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.ext.asyncio import create_async_engine

from app.config.onboarding_config import config
from app.models.subscription_events import SubscriptionEvent
from migrations.upgrade_payment_attempts import upgrade as upgrade_payment_attempts


ACTIVE_RENEWAL_INDEX = "uq_payments_one_active_renewal_per_subscription"
IDEMPOTENCY_KEY_INDEX = "uq_payments_idempotency_key"
PAYMENT_INDEXES = {
    "ix_payments_user_id": "user_id",
    "ix_payments_business_account_id": "business_account_id",
    "ix_payments_subscription_id": "subscription_id",
    "ix_payments_onboarding_id": "onboarding_id",
}
ACTIVE_RENEWAL_PREDICATE = (
    "payment_type = 'renewal' AND status IN ('pending', 'processing')"
)


def upgrade(connection) -> None:
    upgrade_payment_attempts(connection)

    inspector = inspect(connection)
    payment_columns = {
        column["name"]: column
        for column in inspector.get_columns("payments")
    }
    missing_columns = {
        "user_id",
        "business_account_id",
        "subscription_id",
        "idempotency_key",
        "payment_type",
    } - payment_columns.keys()

    operations = Operations(MigrationContext.configure(connection))
    if missing_columns or (
        "onboarding_id" in payment_columns
        and payment_columns["onboarding_id"]["nullable"] is False
    ):
        with operations.batch_alter_table("payments") as batch:
            if "user_id" in missing_columns:
                batch.add_column(
                    Column(
                        "user_id",
                        UUID(as_uuid=True),
                        ForeignKey("users.id", name="fk_payments_user_id_users"),
                        nullable=True,
                    )
                )
            if "business_account_id" in missing_columns:
                batch.add_column(
                    Column(
                        "business_account_id",
                        UUID(as_uuid=True),
                        ForeignKey(
                            "business_accounts.id",
                            name="fk_payments_business_account_id_business_accounts",
                        ),
                        nullable=True,
                    )
                )
            if "subscription_id" in missing_columns:
                batch.add_column(
                    Column(
                        "subscription_id",
                        UUID(as_uuid=True),
                        ForeignKey(
                            "subscriptions.id",
                            name="fk_payments_subscription_id_subscriptions",
                        ),
                        nullable=True,
                    )
                )
            if "idempotency_key" in missing_columns:
                batch.add_column(Column("idempotency_key", String(255), nullable=True))
            if "payment_type" in missing_columns:
                batch.add_column(
                    Column(
                        "payment_type",
                        String(32),
                        nullable=False,
                        server_default=text("'initial'"),
                    )
                )
            if (
                "onboarding_id" in payment_columns
                and payment_columns["onboarding_id"]["nullable"] is False
            ):
                batch.alter_column(
                    "onboarding_id",
                    existing_type=payment_columns["onboarding_id"]["type"],
                    nullable=True,
                )

    SubscriptionEvent.__table__.create(connection, checkfirst=True)

    inspector = inspect(connection)
    existing_indexes = {
        index["name"] for index in inspector.get_indexes("payments")
    }
    unique_constraints = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints("payments")
        if constraint["name"] is not None
    }
    if (
        IDEMPOTENCY_KEY_INDEX not in existing_indexes
        and IDEMPOTENCY_KEY_INDEX not in unique_constraints
    ):
        operations = Operations(MigrationContext.configure(connection))
        operations.create_index(
            IDEMPOTENCY_KEY_INDEX,
            "payments",
            ["idempotency_key"],
            unique=True,
        )
    for index_name, column_name in PAYMENT_INDEXES.items():
        if index_name not in existing_indexes:
            operations = Operations(MigrationContext.configure(connection))
            operations.create_index(index_name, "payments", [column_name])
    if ACTIVE_RENEWAL_INDEX not in existing_indexes:
        operations = Operations(MigrationContext.configure(connection))
        operations.create_index(
            ACTIVE_RENEWAL_INDEX,
            "payments",
            ["subscription_id"],
            unique=True,
            postgresql_where=text(ACTIVE_RENEWAL_PREDICATE),
            sqlite_where=text(ACTIVE_RENEWAL_PREDICATE),
        )


async def main() -> None:
    engine = create_async_engine(config.database_url)
    async with engine.begin() as connection:
        await connection.run_sync(upgrade)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
