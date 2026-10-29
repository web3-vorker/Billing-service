import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import configure_mappers
from sqlalchemy.ext.asyncio import create_async_engine

import app.db.session as db_session
from migrations.add_subscription_onboarding_unique import (
    CONSTRAINT_NAME,
    upgrade as upgrade_subscription_onboarding_unique,
)
from app.models import Base, OnboardingSession, Payment, Subscription


def test_model_package_registers_all_models_and_relationships() -> None:
    configure_mappers()

    assert {"onboarding_sessions", "payments", "subscriptions"} <= set(
        Base.metadata.tables
    )
    payments_relationship = inspect(OnboardingSession).relationships["payments"]
    assert payments_relationship.mapper.class_ is Payment
    assert Subscription.__tablename__ == "subscriptions"


@pytest.mark.asyncio
async def test_startup_creates_sqlite_database_and_tables(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "onboarding.db"
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    monkeypatch.setattr(db_session, "engine", test_engine)

    assert not database_path.exists()

    await db_session.initialize_sqlite_database()

    assert database_path.exists()
    async with test_engine.connect() as connection:
        table_names = await connection.run_sync(
            lambda sync_connection: inspect(sync_connection).get_table_names()
        )
    assert {"onboarding_sessions", "payments", "subscriptions"} <= set(table_names)
    async with test_engine.connect() as connection:
        subscription_constraints = await connection.run_sync(
            lambda sync_connection: {
                constraint["name"]
                for constraint in inspect(sync_connection).get_unique_constraints(
                    "subscriptions"
                )
            }
        )
    assert CONSTRAINT_NAME in subscription_constraints
    async with test_engine.connect() as connection:
        session_columns = await connection.run_sync(
            lambda sync_connection: {
                column["name"]
                for column in inspect(sync_connection).get_columns("onboarding_sessions")
            }
        )
    assert "weekend_days" in session_columns

    await db_session.initialize_sqlite_database()
    await test_engine.dispose()


@pytest.mark.asyncio
async def test_startup_adds_weekend_days_to_existing_sqlite_database(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "legacy.db"
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    async with test_engine.begin() as connection:
        await connection.execute(
            text("CREATE TABLE onboarding_sessions (id CHAR(32) PRIMARY KEY)")
        )
    monkeypatch.setattr(db_session, "engine", test_engine)

    await db_session.initialize_sqlite_database()

    async with test_engine.connect() as connection:
        columns = await connection.run_sync(
            lambda sync_connection: {
                column["name"]
                for column in inspect(sync_connection).get_columns("onboarding_sessions")
            }
        )
        await connection.execute(
            text(
                "INSERT INTO onboarding_sessions (id) "
                "VALUES ('legacy-row')"
            )
        )
        default_weekends = await connection.scalar(
            text(
                "SELECT weekend_days FROM onboarding_sessions "
                "WHERE id = 'legacy-row'"
            )
        )
    assert "weekend_days" in columns
    assert default_weekends == "[]"

    await test_engine.dispose()


@pytest.mark.asyncio
async def test_startup_adds_onboarding_user_and_account_links(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "legacy-onboarding-links.db"
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{database_path}")
    async with test_engine.begin() as connection:
        await connection.execute(
            text(
                "CREATE TABLE onboarding_sessions "
                "(id CHAR(32) PRIMARY KEY, owner_tg_id BIGINT)"
            )
        )
        await connection.execute(
            text(
                "INSERT INTO onboarding_sessions (id, owner_tg_id) "
                "VALUES ('legacy-session', 123)"
            )
        )
    monkeypatch.setattr(db_session, "engine", test_engine)

    await db_session.initialize_sqlite_database()

    async with test_engine.connect() as connection:
        columns = await connection.run_sync(
            lambda sync_connection: {
                column["name"]
                for column in inspect(sync_connection).get_columns(
                    "onboarding_sessions"
                )
            }
        )
        indexes = await connection.run_sync(
            lambda sync_connection: {
                index["name"]
                for index in inspect(sync_connection).get_indexes(
                    "onboarding_sessions"
                )
            }
        )
        row = (
            await connection.execute(
                text(
                    "SELECT user_id, business_account_id "
                    "FROM onboarding_sessions WHERE id = 'legacy-session'"
                )
            )
        ).one()

    assert {"user_id", "business_account_id"} <= columns
    assert {
        "ix_onboarding_sessions_user_id",
        "ix_onboarding_sessions_business_account_id",
    } <= indexes
    assert row == (None, None)

    await db_session.initialize_sqlite_database()
    await test_engine.dispose()


@pytest.mark.asyncio
async def test_database_initializer_does_not_create_non_sqlite_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NonSQLiteDialect:
        name = "postgresql"

    class NonSQLiteEngine:
        dialect = NonSQLiteDialect()

        def begin(self):
            raise AssertionError("Non-SQLite database must not be initialized here")

    monkeypatch.setattr(db_session, "engine", NonSQLiteEngine())

    await db_session.initialize_sqlite_database()


def test_subscription_onboarding_migration_adds_unique_constraint() -> None:
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE subscriptions (
                id CHAR(32) PRIMARY KEY,
                onboarding_id CHAR(32)
            )
            """
        )
        connection.exec_driver_sql(
            "INSERT INTO subscriptions (id, onboarding_id) "
            "VALUES ('subscription-1', 'onboarding-1')"
        )

        upgrade_subscription_onboarding_unique(connection)
        upgrade_subscription_onboarding_unique(connection)
        constraints = {
            constraint["name"]
            for constraint in inspect(connection).get_unique_constraints(
                "subscriptions"
            )
        }

        assert CONSTRAINT_NAME in constraints
        with pytest.raises(IntegrityError):
            connection.exec_driver_sql(
                "INSERT INTO subscriptions (id, onboarding_id) "
                "VALUES ('subscription-2', 'onboarding-1')"
            )
    engine.dispose()


def test_subscription_onboarding_migration_rejects_existing_duplicates() -> None:
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE TABLE subscriptions (
                id CHAR(32) PRIMARY KEY,
                onboarding_id CHAR(32)
            )
            """
        )
        connection.exec_driver_sql(
            "INSERT INTO subscriptions (id, onboarding_id) VALUES "
            "('subscription-1', 'onboarding-1'), "
            "('subscription-2', 'onboarding-1')"
        )

        with pytest.raises(RuntimeError, match="duplicate subscriptions"):
            upgrade_subscription_onboarding_unique(connection)
    engine.dispose()
