from typing import Annotated
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config.onboarding_config import config
from app.models import Base


engine = create_async_engine(config.database_url)
new_session = async_sessionmaker(engine, expire_on_commit=False)


async def initialize_sqlite_database() -> None:
  if engine.dialect.name != "sqlite":
    return

  from migrations.add_weekend_days import upgrade

  async with engine.begin() as connection:
    await connection.run_sync(Base.metadata.create_all)
    await connection.run_sync(upgrade)
    from migrations.add_onboarding_account_links import upgrade as upgrade_account_links

    await connection.run_sync(upgrade_account_links)
    from migrations.add_renewal_support import upgrade as upgrade_renewal_support

    await connection.run_sync(upgrade_renewal_support)
    from migrations.add_subscription_onboarding_unique import (
        upgrade as upgrade_subscription_onboarding_unique,
    )

    await connection.run_sync(upgrade_subscription_onboarding_unique)


async def get_session():
  async with new_session() as session:
    yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]