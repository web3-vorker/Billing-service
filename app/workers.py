import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy import and_, or_, select

from app.clients.backend import BackendClient
from app.clients.gateway import GatewayClient
from app.db.session import new_session
from app.models.business_accounts import BusinessAccount
from app.models.onboarding_sessions import OnboardingSession
from app.models.payments import Payment
from app.models.subscriptions import Subscription
from app.models.users import User
from app.schemas.backend import DeactivateBusinessRequest
from app.schemas.gateway import DeactivateBotRequest
from app.utils.logger import logger


WORKER_INTERVAL_SECONDS = 15 * 60
EXPIRING_SUBSCRIPTION_WINDOW = timedelta(days=1)
UNPAID_ACCOUNT_RETENTION = timedelta(days=3)


@dataclass(frozen=True)
class ExpiringSubscription:
    subscription_id: UUID
    business_account_id: UUID
    owner_telegram_id: int
    current_period_end: datetime


async def _deactivate_external_resources(
    account: BusinessAccount,
    *,
    require_identifiers: bool = True,
) -> None:
    if require_identifiers and (
        account.main_backend_business_id is None or account.bot_tg_id is None
    ):
        raise RuntimeError(
            f"Business account {account.id} is missing external resource identifiers"
        )

    if account.main_backend_business_id is not None:
        async with BackendClient() as backend:
            backend_response = await backend.deactivate_business(
                DeactivateBusinessRequest(
                    business_id=account.main_backend_business_id
                )
            )
        if backend_response.is_active:
            raise RuntimeError(
                f"Main Backend did not deactivate business "
                f"{account.main_backend_business_id}"
            )

    if account.bot_tg_id is not None:
        async with GatewayClient() as gateway:
            gateway_response = await gateway.deactivate_bot(
                DeactivateBotRequest(bot_tg_id=account.bot_tg_id)
            )
        if not gateway_response.success:
            raise RuntimeError(
                f"Gateway did not deactivate bot {account.bot_tg_id}: "
                f"{gateway_response.message}"
            )


async def deactivate_expired_accounts_once() -> int:
    """Deactivate resources whose accounts have no unexpired active subscription."""
    now = datetime.now(timezone.utc)
    deactivated_count = 0

    async with new_session() as session:
        account_ids_result = await session.execute(
            select(BusinessAccount.id)
            .where(
                BusinessAccount.subscriptions.any(
                    and_(
                        Subscription.status == "active",
                        Subscription.current_period_end <= now,
                    )
                )
            )
        )
        account_ids = list(account_ids_result.scalars().all())

        for account_id in account_ids:
            account_result = await session.execute(
                select(BusinessAccount)
                .where(BusinessAccount.id == account_id)
                .with_for_update()
            )
            account = account_result.scalar_one_or_none()
            if account is None:
                continue

            expired_result = await session.execute(
                select(Subscription)
                .where(
                    Subscription.business_account_id == account_id,
                    Subscription.status == "active",
                    Subscription.current_period_end <= now,
                )
                .with_for_update()
            )
            expired_subscriptions = list(expired_result.scalars().all())
            if not expired_subscriptions:
                continue

            valid_subscription_result = await session.execute(
                select(Subscription.id)
                .where(
                    Subscription.business_account_id == account_id,
                    Subscription.status == "active",
                    or_(
                        Subscription.current_period_end.is_(None),
                        Subscription.current_period_end > now,
                    ),
                )
                .limit(1)
            )
            if valid_subscription_result.scalar_one_or_none():
                for subscription in expired_subscriptions:
                    subscription.status = "expired"
                    subscription.updated_at = now
                continue

            try:
                await _deactivate_external_resources(account)
            except Exception:
                logger.exception(
                    "Failed to deactivate expired business account %s",
                    account.id,
                )
                continue

            for subscription in expired_subscriptions:
                subscription.status = "expired"
                subscription.updated_at = now
            account.status = "expired"
            account.updated_at = now
            deactivated_count += 1

        await session.commit()

    return deactivated_count


async def collect_expiring_subscriptions_once() -> list[ExpiringSubscription]:
    """Collect subscriptions expiring within one day; notification delivery is not wired yet."""
    now = datetime.now(timezone.utc)
    cutoff = now + EXPIRING_SUBSCRIPTION_WINDOW

    async with new_session() as session:
        result = await session.execute(
            select(
                Subscription.id,
                Subscription.business_account_id,
                User.telegram_id,
                Subscription.current_period_end,
            )
            .join(
                BusinessAccount,
                Subscription.business_account_id == BusinessAccount.id,
            )
            .join(User, BusinessAccount.owner_user_id == User.id)
            .where(
                Subscription.status == "active",
                Subscription.current_period_end > now,
                Subscription.current_period_end <= cutoff,
            )
            .order_by(Subscription.current_period_end, Subscription.id)
        )
        expiring = [
            ExpiringSubscription(
                subscription_id=row.id,
                business_account_id=row.business_account_id,
                owner_telegram_id=row.telegram_id,
                current_period_end=row.current_period_end,
            )
            for row in result
        ]

    logger.info("Collected %d subscriptions expiring within one day", len(expiring))
    return expiring


async def cleanup_unpaid_accounts_once() -> int:
    """Delete untouched provisioning accounts older than three days with no linked billing."""
    cutoff = datetime.now(timezone.utc) - UNPAID_ACCOUNT_RETENTION
    linked_onboarding_payment = (
        select(Payment.id)
        .join(
            OnboardingSession,
            Payment.onboarding_id == OnboardingSession.id,
        )
        .where(OnboardingSession.business_account_id == BusinessAccount.id)
        .exists()
    )

    async with new_session() as session:
        deleted_count = 0
        result = await session.execute(
            select(BusinessAccount).where(
                BusinessAccount.created_at <= cutoff,
                BusinessAccount.updated_at == BusinessAccount.created_at,
                ~BusinessAccount.subscriptions.any(),
                ~BusinessAccount.payments.any(),
                ~linked_onboarding_payment,
            ).with_for_update(skip_locked=True)
        )
        accounts = list(result.scalars().all())

        for account in accounts:
            try:
                await _deactivate_external_resources(
                    account,
                    require_identifiers=False,
                )
            except Exception:
                logger.exception(
                    "Failed to clean up external resources for unpaid "
                    "business account %s",
                    account.id,
                )
                continue

            still_eligible = await session.execute(
                select(BusinessAccount.id).where(
                    BusinessAccount.id == account.id,
                    BusinessAccount.created_at <= cutoff,
                    BusinessAccount.updated_at == BusinessAccount.created_at,
                    ~BusinessAccount.subscriptions.any(),
                    ~BusinessAccount.payments.any(),
                    ~linked_onboarding_payment,
                )
            )
            if still_eligible.scalar_one_or_none() is None:
                continue

            await session.delete(account)
            deleted_count += 1

        await session.commit()

    if deleted_count:
        logger.info("Deleted %d untouched unpaid business accounts", deleted_count)
    return deleted_count


async def _run_periodically(
    worker_name: str,
    worker: Callable[[], Awaitable[object]],
) -> None:
    while True:
        try:
            await worker()
        except Exception:
            logger.exception("%s failed", worker_name)
        await asyncio.sleep(WORKER_INTERVAL_SECONDS)


async def run_expired_account_worker() -> None:
    await _run_periodically(
        "Expired account worker",
        deactivate_expired_accounts_once,
    )


async def run_expiring_subscription_worker() -> None:
    await _run_periodically(
        "Expiring subscription worker",
        collect_expiring_subscriptions_once,
    )


async def run_unpaid_account_cleanup_worker() -> None:
    await _run_periodically(
        "Unpaid account cleanup worker",
        cleanup_unpaid_accounts_once,
    )
