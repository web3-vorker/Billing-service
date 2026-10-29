"""Add user and business-account links to legacy onboarding tables."""

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, ForeignKey, Index, inspect
from sqlalchemy.dialects.postgresql import UUID

from app.models import OnboardingSession


ONBOARDING_INDEXES = {
    "ix_onboarding_sessions_user_id": "user_id",
    "ix_onboarding_sessions_business_account_id": "business_account_id",
}


def upgrade(connection) -> None:
    inspector = inspect(connection)
    if "onboarding_sessions" not in inspector.get_table_names():
        return

    columns = {
        column["name"]
        for column in inspector.get_columns("onboarding_sessions")
    }
    missing_columns = {"user_id", "business_account_id"} - columns
    if missing_columns:
        operations = Operations(MigrationContext.configure(connection))
        with operations.batch_alter_table("onboarding_sessions") as batch:
            if "user_id" in missing_columns:
                batch.add_column(
                    Column(
                        "user_id",
                        UUID(as_uuid=True),
                        ForeignKey(
                            "users.id",
                            name="fk_onboarding_sessions_user_id_users",
                        ),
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
                            name=(
                                "fk_onboarding_sessions_business_account_id_"
                                "business_accounts"
                            ),
                        ),
                        nullable=True,
                    )
                )

    existing_indexes = {
        index["name"]
        for index in inspect(connection).get_indexes("onboarding_sessions")
    }
    for index_name, column_name in ONBOARDING_INDEXES.items():
        if index_name not in existing_indexes:
            Index(
                index_name,
                OnboardingSession.__table__.c[column_name],
            ).create(
                connection,
                checkfirst=True,
            )
